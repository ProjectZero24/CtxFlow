"""
CtxFlow  ·  Experiment Ingest → Visualize → LaTeX
==================================================

Pipeline
--------
1. INGEST  – fake ML experiment runs (accuracy, loss, latency) are stored as
             Memory nodes in CtxFlow's InMemoryMemoryStore, with SUPERSEDES
             and FOLLOWS provenance edges linking runs to their predecessors.

2. QUERY   – the graph is traversed via edges_for() to reconstruct each run's
             lineage: who superseded whom, what is still valid.

3. VISUALIZE – matplotlib produces three figures:
               • Fig 1: Learning curves (train loss per epoch, all runs)
               • Fig 2: Accuracy vs Latency scatter (sized by importance)
               • Fig 3: Provenance graph (supersession chain)
               Saved as PDF so LaTeX imports them losslessly.

4. LATEX   – a complete, compilable .tex document is generated with figures,
             results table, and provenance notes all pulled from the graph.

Run
---
    cd d:\\DEEPLEARNIING\\CtxFlow
    set PYTHONPATH=src
    python scripts/experiment_to_latex.py

Output in:  out/experiment_report/
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import sys
import textwrap
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from ctxflow.memory.store import (
    Edge, Memory, MemoryType, Provenance, Relation, SourceType, ValidityState,
)
from ctxflow.memory.inMemorystore import InMemoryMemoryStore

OUT = ROOT / "out" / "experiment_report"
OUT.mkdir(parents=True, exist_ok=True)


def sep(title: str) -> None:
    print(f"\n{'─'*60}\n  {title}\n{'─'*60}")


# ─────────────────────────────────────────────────────────────────────────────
# 1.  Fake experiment data
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ExperimentRun:
    run_id: str
    name: str
    model: str
    learning_rate: float
    epochs: int
    train_losses: list[float]
    val_accuracy: float
    latency_ms: float
    supersedes: str | None = None
    importance: float = 0.5
    notes: str = ""


def _make_runs() -> list[ExperimentRun]:
    rng = np.random.default_rng(42)

    def losses(start: float, noise: float, n: int) -> list[float]:
        return [float(start * math.exp(-0.35 * e) + rng.normal(0, noise))
                for e in range(n)]

    return [
        ExperimentRun("run-baseline", "Baseline SGD lr=0.01",
                      "ResNet-18", 0.01, 10, losses(2.3, 0.05, 10),
                      0.712, 24.1, None, 0.6,
                      "Initial experiment; pure SGD."),
        ExperimentRun("run-adam-v1", "Adam v1 lr=1e-3",
                      "ResNet-18", 1e-3, 10, losses(2.3, 0.04, 10),
                      0.761, 25.0, "run-baseline", 0.75,
                      "Switched to Adam; clear improvement."),
        ExperimentRun("run-adam-v2", "Adam v2 + dropout",
                      "ResNet-18", 1e-3, 10, losses(2.1, 0.03, 10),
                      0.789, 25.8, "run-adam-v1", 0.85,
                      "Added dropout=0.3; reduced overfitting."),
        ExperimentRun("run-large", "ResNet-50 scaled",
                      "ResNet-50", 5e-4, 10, losses(1.9, 0.025, 10),
                      0.831, 58.3, "run-adam-v2", 0.90,
                      "Scaled to ResNet-50; best accuracy, higher latency."),
        ExperimentRun("run-pruned", "ResNet-50 pruned 40%%",
                      "ResNet-50-pruned", 5e-4, 10, losses(2.0, 0.03, 10),
                      0.818, 31.2, None, 0.80,
                      "Magnitude pruning at 40%%; parallel branch from run-large."),
    ]


# ─────────────────────────────────────────────────────────────────────────────
# 2.  Ingest into CtxFlow InMemoryMemoryStore
# ─────────────────────────────────────────────────────────────────────────────

def _pseudo_embed(text: str, dim: int = 32) -> list[float]:
    h = hashlib.sha256(text.encode()).digest()
    vec = [(b / 127.5) - 1.0 for b in h]
    while len(vec) < dim:
        vec.extend(vec)
    return vec[:dim]


async def ingest_runs(store: InMemoryMemoryStore, runs: list[ExperimentRun]) -> None:
    sep("INGEST  experiment runs → CtxFlow InMemoryMemoryStore")
    for run in runs:
        text = (
            f"Experiment: {run.name}\n"
            f"Model={run.model}  LR={run.learning_rate}  Epochs={run.epochs}\n"
            f"Val-accuracy={run.val_accuracy:.3f}  Latency={run.latency_ms:.1f}ms\n"
            f"Notes: {run.notes}"
        )
        mem = Memory(
            id=run.run_id,
            text=text,
            embedding=_pseudo_embed(text),
            memory_type=MemoryType.OBSERVATION,
            created_at=datetime.now(timezone.utc),
            project_id="exp-demo",
            importance=run.importance,
            source="training_harness",
        )
        await store.add(mem)
        await store.add_provenance(Provenance(
            memory_id=run.run_id,
            source_type=SourceType.TOOL_OUTPUT,
            source_id="training_harness",
        ))
        print(f"  ✓ {run.run_id:22s}  accuracy={run.val_accuracy:.3f}  "
              f"latency={run.latency_ms:.1f}ms")

    print()
    for run in runs:
        if run.supersedes:
            await store.add_edge(Edge(src=run.run_id, dst=run.supersedes,
                                     relation=Relation.SUPERSEDES, weight=1.0))
            await store.add_edge(Edge(src=run.run_id, dst=run.supersedes,
                                     relation=Relation.FOLLOWS,    weight=1.0))
            print(f"  ↑ {run.run_id} supersedes {run.supersedes}")
    # pruned is a sibling of large, not supersession — link with RELATED_TO
    await store.add_edge(Edge(src="run-pruned", dst="run-large",
                              relation=Relation.RELATED_TO, weight=0.8))
    print("  ↔ run-pruned related_to run-large  (parallel branch)")


# ─────────────────────────────────────────────────────────────────────────────
# 3.  Query provenance from graph
# ─────────────────────────────────────────────────────────────────────────────

async def query_graph(
    store: InMemoryMemoryStore,
    runs: list[ExperimentRun],
) -> dict[str, dict]:
    sep("QUERY  graph for provenance-annotated metrics")
    all_ids = [r.run_id for r in runs]
    out_edges = await store.edges_for(all_ids, project_id="exp-demo", direction="out")
    in_edges  = await store.edges_for(all_ids, project_id="exp-demo", direction="in")

    supersedes_map: dict[str, list[str]] = {r.run_id: [] for r in runs}
    superseded_by_map: dict[str, list[str]] = {r.run_id: [] for r in runs}

    for e in out_edges:
        if e.relation == Relation.SUPERSEDES and e.src in supersedes_map:
            supersedes_map[e.src].append(e.dst)
    for e in in_edges:
        if e.relation == Relation.SUPERSEDES and e.dst in superseded_by_map:
            superseded_by_map[e.dst].append(e.src)

    enriched: dict[str, dict] = {}
    run_lookup = {r.run_id: r for r in runs}
    for run in runs:
        sup_by = superseded_by_map[run.run_id]
        validity = "superseded" if sup_by else "valid"
        enriched[run.run_id] = {
            "name": run.name,
            "model": run.model,
            "lr": run.learning_rate,
            "val_accuracy": run.val_accuracy,
            "latency_ms": run.latency_ms,
            "train_losses": run.train_losses,
            "epochs": run.epochs,
            "importance": run.importance,
            "notes": run.notes,
            "supersedes": supersedes_map[run.run_id],
            "superseded_by": sup_by,
            "validity": validity,
        }
        print(f"  {run.run_id:22s}  validity={validity:11s}  "
              f"superseded_by={sup_by or '—'}")
    return enriched


# ─────────────────────────────────────────────────────────────────────────────
# 4.  Visualize
# ─────────────────────────────────────────────────────────────────────────────

COLORS = {
    "run-baseline": "#9e9e9e",
    "run-adam-v1":  "#42a5f5",
    "run-adam-v2":  "#26c6da",
    "run-large":    "#66bb6a",
    "run-pruned":   "#ffa726",
}


def fig_learning_curves(enriched: dict[str, dict]) -> Path:
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for rid, d in enriched.items():
        is_valid = d["validity"] == "valid"
        ax.plot(range(d["epochs"]), d["train_losses"],
                label=d["name"], color=COLORS[rid],
                linestyle="-" if is_valid else "--",
                linewidth=2.0 if is_valid else 1.1,
                alpha=0.95 if is_valid else 0.45)
    ax.set_xlabel("Epoch", fontsize=12)
    ax.set_ylabel("Training Loss", fontsize=12)
    ax.set_title("Learning Curves by Run\n(dashed = superseded in graph)", fontsize=13)
    ax.legend(fontsize=8, loc="upper right")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    out = OUT / "fig_learning_curves.pdf"
    fig.savefig(out)
    plt.close(fig)
    print(f"  → {out.name}")
    return out


def fig_accuracy_latency(enriched: dict[str, dict]) -> Path:
    fig, ax = plt.subplots(figsize=(7, 5))
    for rid, d in enriched.items():
        alpha  = 1.0 if d["validity"] == "valid" else 0.35
        marker = "o" if d["validity"] == "valid" else "X"
        ax.scatter(d["latency_ms"], d["val_accuracy"],
                   s=d["importance"] * 500, color=COLORS[rid],
                   marker=marker, alpha=alpha,
                   edgecolors="black", linewidths=0.8, zorder=3)
        ax.annotate(rid.replace("run-", ""),
                    (d["latency_ms"], d["val_accuracy"]),
                    textcoords="offset points", xytext=(6, 4),
                    fontsize=7.5, color=COLORS[rid])
    ax.set_xlabel("Inference Latency (ms)", fontsize=12)
    ax.set_ylabel("Validation Accuracy", fontsize=12)
    ax.set_title("Accuracy vs Latency\n(bubble = importance  ×  = superseded)", fontsize=13)
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    out = OUT / "fig_accuracy_latency.pdf"
    fig.savefig(out)
    plt.close(fig)
    print(f"  → {out.name}")
    return out


def fig_provenance_graph(enriched: dict[str, dict], runs: list[ExperimentRun]) -> Path:
    fig, ax = plt.subplots(figsize=(10, 3.8))
    ax.axis("off")
    pos = {
        "run-baseline": (0,  0),
        "run-adam-v1":  (2,  0),
        "run-adam-v2":  (4,  0),
        "run-large":    (6,  0),
        "run-pruned":   (6, -1.4),
    }
    for rid, (x, y) in pos.items():
        d = enriched[rid]
        alpha = 1.0 if d["validity"] == "valid" else 0.4
        bbox  = dict(boxstyle="round,pad=0.45", fc=COLORS[rid],
                     alpha=alpha, ec="black", lw=1.3)
        label = rid.replace("run-", "").upper()
        ax.text(x, y, f"{label}\nacc={d['val_accuracy']:.3f}",
                ha="center", va="center", fontsize=8.5,
                fontweight="bold", bbox=bbox, color="white")
    for run in runs:
        if run.supersedes and run.supersedes in pos:
            x0, y0 = pos[run.supersedes]
            x1, y1 = pos[run.run_id]
            ax.annotate("", xy=(x1 - 0.38, y1), xytext=(x0 + 0.38, y0),
                        arrowprops=dict(arrowstyle="->", color="#333", lw=1.6))
    # pruning branch
    x0, y0 = pos["run-large"]
    x1, y1 = pos["run-pruned"]
    ax.annotate("pruning", xy=(x1, y1 + 0.28), xytext=(x0, y0 - 0.28),
                fontsize=7, color="#888",
                arrowprops=dict(arrowstyle="->", color="#aaa",
                                lw=1.0, linestyle="dashed"))
    ax.set_xlim(-0.9, 7.6)
    ax.set_ylim(-2.1, 0.9)
    ax.set_title("Experiment Provenance  (→ supersedes)", fontsize=12, pad=10)
    fig.tight_layout()
    out = OUT / "fig_provenance.pdf"
    fig.savefig(out)
    plt.close(fig)
    print(f"  → {out.name}")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 5.  LaTeX report
# ─────────────────────────────────────────────────────────────────────────────

def _tex(s: str) -> str:
    return (s.replace("&", r"\&").replace("%", r"\%")
             .replace("_", r"\_").replace("#", r"\#"))


def build_latex(enriched: dict[str, dict]) -> Path:
    sep("BUILD  LaTeX report")

    sorted_runs = sorted(enriched.items(),
                         key=lambda x: x[1]["val_accuracy"], reverse=True)

    rows = ""
    for rid, d in sorted_runs:
        bold  = d["validity"] == "valid"
        b, eb = (r"\textbf{", "}") if bold else ("", "")
        sup_by = ", ".join(_tex(s) for s in d["superseded_by"]) or "—"
        rows += (
            f"  {b}{_tex(d['name'])}{eb} & {_tex(d['model'])} & "
            f"{d['lr']:.0e} & "
            f"{b}{d['val_accuracy']:.3f}{eb} & "
            f"{d['latency_ms']:.1f} & "
            f"{d['importance']:.2f} & "
            f"{_tex(d['validity'])} & "
            f"\\texttt{{{_tex(sup_by)}}} \\\\\n"
        )

    prov_items = ""
    for rid, d in sorted_runs:
        if d["validity"] != "valid":
            continue
        sup = ", ".join(f"\\texttt{{{_tex(s)}}}" for s in d["supersedes"]) or "none"
        prov_items += (
            f"\\item \\textbf{{\\texttt{{{_tex(rid)}}}}} "
            f"supersedes [{sup}]. {_tex(d['notes'])}\n"
        )

    tex = (
        r"\documentclass[11pt, a4paper]{article}" "\n"
        r"\usepackage[margin=2.5cm]{geometry}" "\n"
        r"\usepackage{booktabs,graphicx,hyperref,xcolor,caption,enumitem}" "\n"
        "\n"
        r"\title{\textbf{CtxFlow Experiment Report}\\" "\n"
        r"       \large Auto-generated by the CtxFlow memory pipeline}" "\n"
        r"\author{\texttt{scripts/experiment\_to\_latex.py}}" "\n"
        r"\date{\today}" "\n"
        "\n"
        r"\begin{document}" "\n"
        r"\maketitle" "\n"
        "\n"
        r"\begin{abstract}" "\n"
        r"This report was produced automatically. Five ML experiment runs were" "\n"
        r"ingested as \texttt{Memory} nodes into the CtxFlow" "\n"
        r"\texttt{InMemoryMemoryStore}, with \textsc{supersedes} and" "\n"
        r"\textsc{follows} edges recording their provenance. All figures and" "\n"
        r"table rows were generated by querying the memory graph directly --- no" "\n"
        r"manual annotation." "\n"
        r"\end{abstract}" "\n"
        "\n"
        r"\section{Learning Curves}" "\n"
        r"\begin{figure}[h]" "\n"
        r"  \centering" "\n"
        r"  \includegraphics[width=0.92\linewidth]{fig_learning_curves.pdf}" "\n"
        r"  \caption{Training loss per epoch. Dashed = superseded in the" "\n"
        r"           CtxFlow provenance graph.}" "\n"
        r"  \label{fig:learning}" "\n"
        r"\end{figure}" "\n"
        "\n"
        r"\section{Accuracy vs.\ Latency}" "\n"
        r"\begin{figure}[h]" "\n"
        r"  \centering" "\n"
        r"  \includegraphics[width=0.80\linewidth]{fig_accuracy_latency.pdf}" "\n"
        r"  \caption{Validation accuracy vs.\ inference latency. Bubble size" "\n"
        r"           encodes the CtxFlow importance score. Crosses mark" "\n"
        r"           superseded runs.}" "\n"
        r"  \label{fig:pareto}" "\n"
        r"\end{figure}" "\n"
        "\n"
        r"\section{Provenance Graph}" "\n"
        r"\begin{figure}[h]" "\n"
        r"  \centering" "\n"
        r"  \includegraphics[width=0.95\linewidth]{fig_provenance.pdf}" "\n"
        r"  \caption{Supersession chain reconstructed from the CtxFlow memory" "\n"
        r"           graph. Each arrow means ``the source node supersedes the" "\n"
        r"           target''.}" "\n"
        r"  \label{fig:prov}" "\n"
        r"\end{figure}" "\n"
        "\n"
        r"\section{Results Table}" "\n"
        r"\begin{table}[h]" "\n"
        r"  \centering" "\n"
        r"  \caption{All runs sorted by accuracy. \textbf{Bold} = currently valid.}" "\n"
        r"  \label{tab:results}" "\n"
        r"  \resizebox{\linewidth}{!}{%" "\n"
        r"  \begin{tabular}{lllrrrll}" "\n"
        r"    \toprule" "\n"
        r"    Run & Model & LR & Acc & Lat(ms) & Imp & Validity & Superseded-by \\" "\n"
        r"    \midrule" "\n"
        + rows +
        r"    \bottomrule" "\n"
        r"  \end{tabular}}" "\n"
        r"\end{table}" "\n"
        "\n"
        r"\section{Provenance Notes}" "\n"
        r"Notes for currently \textit{valid} runs, retrieved from the CtxFlow graph:" "\n"
        r"\begin{itemize}[leftmargin=1.5em]" "\n"
        + prov_items +
        r"\end{itemize}" "\n"
        "\n"
        r"\bigskip" "\n"
        r"\noindent\textit{All data above was produced by querying the" "\n"
        r"CtxFlow \texttt{InMemoryMemoryStore}~--- no manual annotation.}" "\n"
        "\n"
        r"\end{document}" "\n"
    )

    out = OUT / "experiment_report.tex"
    out.write_text(tex, encoding="utf-8")
    print(f"  → {out.name}  ({len(tex):,} bytes)")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 6.  Main
# ─────────────────────────────────────────────────────────────────────────────

async def main() -> None:
    print("\n" + "═" * 62)
    print("  CtxFlow  ·  Experiment Ingest → Visualize → LaTeX")
    print("═" * 62)

    runs  = _make_runs()
    store = InMemoryMemoryStore()

    await ingest_runs(store, runs)
    enriched = await query_graph(store, runs)

    sep("VISUALIZE  → PDF figures")
    fig_learning_curves(enriched)
    fig_accuracy_latency(enriched)
    fig_provenance_graph(enriched, runs)

    build_latex(enriched)

    sep("SUMMARY")
    print(f"  Output : {OUT}")
    for f in sorted(OUT.iterdir()):
        print(f"    {f.name}")
    print()
    print("  To compile the LaTeX:")
    print(f'    cd "{OUT}"')
    print("    pdflatex experiment_report.tex")
    print("\n  DONE ✓")


if __name__ == "__main__":
    asyncio.run(main())
