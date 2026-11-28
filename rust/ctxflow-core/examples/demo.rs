//! End-to-end demo: CtxFlow as a live memory layer with fake research data.
//!
//!     cargo run --example demo
//!
//! Scenario: a research assistant ingests 3 papers, 5 claims, 2 authors and
//! 1 concept node, then writes edges across all four layers:
//!
//!   temporal   : follows (paper timeline)
//!   provenance : derived_from, cites (claim ← paper, paper ← paper)
//!   causal     : enables, contradicts (claim → claim)
//!   entity     : authored_by, about_concept (paper ↔ people / concepts)
//!
//! Queries demonstrated:
//!   1. Snapshot stats (node/edge counts per layer)
//!   2. All outgoing edges from paper-P2
//!   3. Provenance chain of claim-C1 (who is it derived from?)
//!   4. Causal walk from claim-C1 (what does it enable, recursively?)
//!   5. BFS 2-hop neighbourhood of paper-P2
//!   6. Time-slice (nodes valid at a specific timestamp)
//!   7. WAL replay (shutdown → restart → verify counts match)
//!   8. Concurrent readers (5 threads, same Arc<Graph>)

use std::sync::Arc;
use std::thread;
use std::time::Instant;

use ctxflow_core::{Category, Direction, EdgeInput, EngineConfig, Layer, MemoryEngine, NodeInput};

fn sep(title: &str) {
    println!("\n{}", "─".repeat(62));
    println!("  {title}");
    println!("{}", "─".repeat(62));
}

fn main() -> ctxflow_core::Result<()> {
    // ── 1. Boot the engine ────────────────────────────────────────────────
    sep("BOOT  MemoryEngine  (WAL → temp/ctxflow_demo.wal)");

    let wal_path = std::env::temp_dir().join("ctxflow_demo.wal");
    let _ = std::fs::remove_file(&wal_path); // fresh start

    let engine = MemoryEngine::start(EngineConfig {
        wal_path: Some(wal_path.clone()),
        sync_on_commit: true,
        ..EngineConfig::default()
    })?;
    let h = engine.handle();
    println!("  engine started, WAL at {}", wal_path.display());

    // ── 2. Register relations ─────────────────────────────────────────────
    sep("REGISTER  relations  (one per conceptual layer)");

    h.register_relation("follows",       Layer::Temporal,   Some(Category::Structural),   "paper timeline ordering")?;
    h.register_relation("derived_from",  Layer::Provenance, Some(Category::Provenance),   "claim ← paper")?;
    h.register_relation("cites",         Layer::Provenance, Some(Category::Provenance),   "paper ← paper")?;
    h.register_relation("enables",       Layer::Causal,     Some(Category::Research),     "claim enables claim")?;
    h.register_relation("contradicts",   Layer::Causal,     Some(Category::Contradiction),"claim contradicts claim")?;
    h.register_relation("authored_by",   Layer::Entity,     Some(Category::Structural),   "paper ↔ author")?;
    h.register_relation("about_concept", Layer::Entity,     Some(Category::Structural),   "paper ↔ concept")?;

    println!("  7 relations registered across 4 layers");

    // ── 3. Insert nodes ───────────────────────────────────────────────────
    sep("INSERT  nodes  (11 total: papers, claims, authors, concept)");

    let t0: i64 = 1_700_000_000_000_000_i64; // baseline in fake unix-micros
    let day: i64 = 86_400_000_000;

    // Papers (spaced 1 day apart)
    h.upsert_node(NodeInput::new("paper-P1").with_type("paper").at(t0))?;
    h.upsert_node(NodeInput::new("paper-P2").with_type("paper").at(t0 + day))?;
    h.upsert_node(NodeInput::new("paper-P3").with_type("paper").at(t0 + 2 * day))?;

    // Claims (extracted from papers, microseconds after t0)
    h.upsert_node(NodeInput::new("claim-C1").with_type("claim").at(t0 + 10))?;
    h.upsert_node(NodeInput::new("claim-C2").with_type("claim").at(t0 + 20))?;
    h.upsert_node(NodeInput::new("claim-C3").with_type("claim").at(t0 + 30))?;
    h.upsert_node(NodeInput::new("claim-C4").with_type("claim").at(t0 + 40))?;
    h.upsert_node(NodeInput::new("claim-C5").with_type("claim").at(t0 + 50))?;

    // Authors
    h.upsert_node(NodeInput::new("author-Alice").with_type("author").at(t0))?;
    h.upsert_node(NodeInput::new("author-Bob").with_type("author").at(t0))?;

    // Concept
    h.upsert_node(NodeInput::new("concept-GraphRAG").with_type("concept").at(t0))?;

    println!("  11 nodes written");

    // ── 4. Insert edges ───────────────────────────────────────────────────
    sep("INSERT  edges  (17 total across 4 layers)");

    // temporal layer
    h.upsert_edge(EdgeInput::new("paper-P1", "paper-P2", "follows"))?;
    h.upsert_edge(EdgeInput::new("paper-P2", "paper-P3", "follows"))?;

    // provenance layer
    h.upsert_edge(EdgeInput::new("claim-C1", "paper-P1", "derived_from").with_confidence(0.95))?;
    h.upsert_edge(EdgeInput::new("claim-C2", "paper-P1", "derived_from").with_confidence(0.80))?;
    h.upsert_edge(EdgeInput::new("claim-C3", "paper-P2", "derived_from").with_confidence(0.90))?;
    h.upsert_edge(EdgeInput::new("claim-C4", "paper-P2", "derived_from").with_confidence(0.70))?;
    h.upsert_edge(EdgeInput::new("claim-C5", "paper-P3", "derived_from").with_confidence(0.85))?;
    h.upsert_edge(EdgeInput::new("paper-P2", "paper-P1", "cites"))?;
    h.upsert_edge(EdgeInput::new("paper-P3", "paper-P2", "cites"))?;

    // causal layer: C1 → C3 → C5 (chain), C2 contradicts C4
    h.upsert_edge(EdgeInput::new("claim-C1", "claim-C3", "enables").with_confidence(0.75))?;
    h.upsert_edge(EdgeInput::new("claim-C3", "claim-C5", "enables").with_confidence(0.60))?;
    h.upsert_edge(EdgeInput::new("claim-C2", "claim-C4", "contradicts").with_confidence(0.88))?;

    // entity layer
    h.upsert_edge(EdgeInput::new("paper-P1", "author-Alice",     "authored_by"))?;
    h.upsert_edge(EdgeInput::new("paper-P2", "author-Alice",     "authored_by"))?;
    h.upsert_edge(EdgeInput::new("paper-P3", "author-Bob",       "authored_by"))?;
    h.upsert_edge(EdgeInput::new("paper-P1", "concept-GraphRAG", "about_concept"))?;
    h.upsert_edge(EdgeInput::new("paper-P2", "concept-GraphRAG", "about_concept"))?;

    println!("  17 edges written");

    // ── 5. Take a snapshot ────────────────────────────────────────────────
    let snap = h.snapshot();

    sep("QUERY 1 — Graph stats");
    println!("  nodes         : {}", snap.node_count());
    println!("  edges (total) : {}", snap.edge_count());
    println!("  ├─ temporal   : {}", snap.layer_edge_count(Layer::Temporal));
    println!("  ├─ provenance : {}", snap.layer_edge_count(Layer::Provenance));
    println!("  ├─ causal     : {}", snap.layer_edge_count(Layer::Causal));
    println!("  └─ entity     : {}", snap.layer_edge_count(Layer::Entity));

    // ── 6. Outgoing edges from paper-P2 ───────────────────────────────────
    sep("QUERY 2 — Outgoing edges from paper-P2 (all layers)");
    let out_p2 = snap.out_edges("paper-P2", None);
    println!("  {} outgoing edge(s):", out_p2.len());
    for e in &out_p2 {
        let dst = snap.key(e.dst).map(|k| k.to_string()).unwrap_or_else(|| format!("#{}", e.dst.0));
        let rel = snap.relation_name(e.relation).unwrap_or_else(|| format!("rel#{}", e.relation.0));
        let layer = snap.relation(e.relation).map(|s| s.layer.as_str().to_string()).unwrap_or_default();
        println!("  paper-P2 --[{rel}]--> {dst}  layer={layer}  conf={:.2}", e.confidence);
    }

    // ── 7. Provenance chain of claim-C1 ───────────────────────────────────
    sep("QUERY 3 — Provenance chain of claim-C1");
    let chain = snap.trace_provenance("claim-C1", 5);
    if let Some(chain) = &chain {
        println!("  root: claim-C1   steps: {}", chain.steps.len());
        for step in &chain.steps {
            let key = snap.key(step.node).map(|k| k.to_string()).unwrap_or_else(|| format!("#{}", step.node.0));
            if let Some(edge) = &step.edge {
                let rel = snap.relation_name(edge.relation).unwrap_or_default();
                println!("  → {key}  via [{rel}]  conf={:.2}", edge.confidence);
            } else {
                println!("  → {key}  (root)");
            }
        }
        if chain.contradictions.is_empty() {
            println!("  no contradictions detected");
        } else {
            println!("  {} contradiction(s) detected", chain.contradictions.len());
        }
    } else {
        println!("  node not found");
    }

    // ── 8. Causal walk from claim-C1 ──────────────────────────────────────
    sep("QUERY 4 — Causal walk from claim-C1  (depth=4, min_conf=0.4)");
    let causal = snap.causal_walk("claim-C1", Direction::Out, 4, 0.4, None);
    println!("  {} hop(s) reachable:", causal.len());
    let mut sorted = causal;
    sorted.sort_by(|a, b| a.depth.cmp(&b.depth).then(b.confidence.total_cmp(&a.confidence)));
    for hop in &sorted {
        let key = snap.key(hop.node).map(|k| k.to_string()).unwrap_or_else(|| format!("#{}", hop.node.0));
        println!("  depth={} → {key}  accumulated_conf={:.3}", hop.depth, hop.confidence);
    }

    // ── 9. BFS neighbourhood of paper-P2 ──────────────────────────────────
    sep("QUERY 5 — BFS 2-hop neighbourhood of paper-P2 (all layers)");
    let bfs = snap.bfs_distances("paper-P2", 2, &[]);
    let mut bfs_sorted: Vec<_> = bfs.iter().collect();
    bfs_sorted.sort_by_key(|(_, &d)| d);
    println!("  {} nodes reachable within 2 hops:", bfs_sorted.len());
    for (id, dist) in &bfs_sorted {
        let key = snap.key(**id).map(|k| k.to_string()).unwrap_or_else(|| format!("#{}", id.0));
        println!("  hop={dist}  {key}");
    }

    // ── 10. Time-slice ────────────────────────────────────────────────────
    sep("QUERY 6 — Nodes valid at t0 + 1.5 days (between paper-P1 and paper-P2)");
    let slice_t = t0 + (day as f64 * 1.5) as i64;
    let valid_at = snap.nodes_valid_at(slice_t);
    println!("  {} node(s) valid at that timestamp:", valid_at.len());
    for id in &valid_at {
        let key = snap.key(*id).map(|k| k.to_string()).unwrap_or_else(|| format!("#{}", id.0));
        println!("  • {key}");
    }

    // ── 11. WAL replay ────────────────────────────────────────────────────
    sep("QUERY 7 — WAL replay: shutdown → restart → verify state");
    let nc_before = snap.node_count();
    let ec_before = snap.edge_count();
    drop(snap);
    engine.shutdown()?;
    println!("  engine shut down  (nodes={nc_before}  edges={ec_before})");

    let engine2 = MemoryEngine::start(EngineConfig {
        wal_path: Some(wal_path.clone()),
        ..EngineConfig::default()
    })?;
    let h2    = engine2.handle();
    let snap2 = h2.snapshot();

    println!("  engine restarted from WAL");
    println!("  nodes after replay : {}", snap2.node_count());
    println!("  edges after replay : {}", snap2.edge_count());
    assert_eq!(snap2.node_count(), nc_before);
    assert_eq!(snap2.edge_count(), ec_before);
    println!("  ✓ counts match — WAL replay correct");

    // ── 12. Concurrent readers ────────────────────────────────────────────
    sep("QUERY 8 — 5 concurrent reader threads on shared Arc<Graph>");
    let shared: Arc<ctxflow_core::Graph> = snap2.clone();
    let t_start = Instant::now();

    let handles: Vec<_> = (0..5u8)
        .map(|tid| {
            let s = shared.clone();
            thread::spawn(move || {
                let chain  = s.trace_provenance("claim-C3", 10);
                let causal = s.causal_walk("claim-C1", Direction::Out, 4, 0.4, None);
                let bfs    = s.bfs_distances("paper-P2", 2, &[]);
                let psteps = chain.map(|c| c.steps.len()).unwrap_or(0);
                (tid, psteps, causal.len(), bfs.len())
            })
        })
        .collect();

    for jh in handles {
        let (tid, psteps, chops, bnodes) = jh.join().unwrap();
        println!("  thread-{tid}: provenance_steps={psteps}  causal_hops={chops}  bfs_nodes={bnodes}");
    }
    println!("  all 5 threads done in {:.2}ms", t_start.elapsed().as_secs_f64() * 1000.0);

    engine2.shutdown()?;

    sep("DONE — CtxFlow memory layer verified end-to-end");
    Ok(())
}
