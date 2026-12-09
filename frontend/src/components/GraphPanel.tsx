import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import { Maximize, Minus, Network, Plus, RefreshCw, Search, X } from "lucide-react";
import { api } from "../api";
import type { GraphData, GraphEdge, GraphNode, GraphPage } from "../types";
import { useApp } from "../store/AppContext";

interface Point {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

interface Viewport {
  x: number;
  y: number;
  zoom: number;
}

interface DragState {
  pointerId: number;
  nodeId: string | null;
  lastX: number;
  lastY: number;
  moved: boolean;
}

const NODE_TYPES = new Set([
  "paper", "claim", "method", "result", "finding", "hypothesis", "note", "answer", "source",
]);
const REFRESH_INTERVAL_MS = 2500;

// Canvas cannot read CSS variables, so the theme tokens are resolved here.
interface Palette {
  nodes: Record<string, string>;
  edge: string;
  edgeActive: string;
  contradicts: string;
  selected: string;
  label: string;
  bg: string;
  font: string;
}

function readPalette(): Palette {
  const style = getComputedStyle(document.documentElement);
  const token = (name: string) => style.getPropertyValue(`--graph-${name}`).trim();
  const nodes: Record<string, string> = { superseded: token("superseded"), generic: token("generic") };
  for (const type of NODE_TYPES) nodes[type] = token(type);
  return {
    nodes,
    edge: token("edge"),
    edgeActive: token("edge-active"),
    contradicts: style.getPropertyValue("--danger").trim() || token("edge-active"),
    selected: token("selected"),
    label: token("label"),
    bg: token("bg"),
    font: style.getPropertyValue("--font-sans").trim(),
  };
}

/** Human-readable label: a paper's title, else the summary or text. */
function nodeLabel(node: GraphNode, length = 60): string {
  const raw = node.metadata?.title;
  const title = typeof raw === "string" ? raw : "";
  return (title || node.summary || node.content || node.node_type).replace(/\s+/g, " ").slice(0, length);
}

function typeToken(type: string): string {
  return NODE_TYPES.has(type) ? type : "generic";
}

function nodeToken(node: GraphNode): string {
  return node.status === "superseded" ? "superseded" : typeToken(node.node_type);
}

function hashString(value: string): number {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function layoutGraph(data: GraphData, previous: Map<string, Point>): Map<string, Point> {
  const nodes = data.nodes;
  if (!nodes.length) return new Map();

  const worldWidth = Math.max(1400, Math.sqrt(nodes.length) * 70);
  const worldHeight = Math.max(900, worldWidth * 0.68);
  const groups = new Map<string, GraphNode[]>();
  for (const node of nodes) {
    const group = groups.get(node.node_type) ?? [];
    group.push(node);
    groups.set(node.node_type, group);
  }

  const types = [...groups.keys()].sort();
  const positions = new Map<string, Point>();
  const indexById = new Map<string, number>();
  nodes.forEach((node, index) => indexById.set(node.id, index));
  const neighbors = new Map<string, string[]>();
  for (const edge of data.edges) {
    if (!indexById.has(edge.source_id) || !indexById.has(edge.target_id)) continue;
    const sourceNeighbors = neighbors.get(edge.source_id) ?? [];
    sourceNeighbors.push(edge.target_id);
    neighbors.set(edge.source_id, sourceNeighbors);
    const targetNeighbors = neighbors.get(edge.target_id) ?? [];
    targetNeighbors.push(edge.source_id);
    neighbors.set(edge.target_id, targetNeighbors);
  }

  types.forEach((type, typeIndex) => {
    const group = groups.get(type) ?? [];
    const angle = (typeIndex / Math.max(types.length, 1)) * Math.PI * 2 - Math.PI / 2;
    const clusterX = worldWidth / 2 + Math.cos(angle) * worldWidth * 0.24;
    const clusterY = worldHeight / 2 + Math.sin(angle) * worldHeight * 0.24;
    const radius = Math.max(54, Math.sqrt(group.length) * 24);

    group.forEach((node, groupIndex) => {
      const old = previous.get(node.id);
      if (old) {
        positions.set(node.id, { ...old, vx: 0, vy: 0 });
        return;
      }

      const connected = (neighbors.get(node.id) ?? [])
        .map((id) => previous.get(id))
        .filter((point): point is Point => point !== undefined);
      if (connected.length) {
        const center = connected.reduce(
          (sum, point) => ({ x: sum.x + point.x, y: sum.y + point.y }),
          { x: 0, y: 0 }
        );
        const seed = hashString(node.id);
        const jitterAngle = (seed / 0xffffffff) * Math.PI * 2;
        const jitterRadius = 24 + ((seed >>> 8) % 42);
        positions.set(node.id, {
          x: center.x / connected.length + Math.cos(jitterAngle) * jitterRadius,
          y: center.y / connected.length + Math.sin(jitterAngle) * jitterRadius,
          vx: 0,
          vy: 0,
        });
        return;
      }

      const seed = hashString(node.id);
      const angleOffset = ((seed % 10000) / 10000) * Math.PI * 2;
      const distance = radius * Math.sqrt((groupIndex + 0.5) / Math.max(group.length, 1));
      const angleAtNode = groupIndex * 2.399963 + angleOffset;
      positions.set(node.id, {
        x: clusterX + Math.cos(angleAtNode) * distance,
        y: clusterY + Math.sin(angleAtNode) * distance,
        vx: 0,
        vy: 0,
      });
    });
  });

  const iterations = previous.size ? 12 : nodes.length > 1800 ? 24 : 38;
  const cellSize = 100;
  const maximumSpeed = 11;
  for (let iteration = 0; iteration < iterations; iteration += 1) {
    const cells = new Map<string, string[]>();
    for (const node of nodes) {
      const point = positions.get(node.id);
      if (!point) continue;
      const key = `${Math.floor(point.x / cellSize)}:${Math.floor(point.y / cellSize)}`;
      const cell = cells.get(key) ?? [];
      cell.push(node.id);
      cells.set(key, cell);
    }

    for (const node of nodes) {
      const point = positions.get(node.id);
      if (!point) continue;
      const cellX = Math.floor(point.x / cellSize);
      const cellY = Math.floor(point.y / cellSize);
      for (let offsetX = -1; offsetX <= 1; offsetX += 1) {
        for (let offsetY = -1; offsetY <= 1; offsetY += 1) {
          const nearby = cells.get(`${cellX + offsetX}:${cellY + offsetY}`) ?? [];
          for (const nearbyId of nearby) {
            if (nearbyId <= node.id) continue;
            const other = positions.get(nearbyId);
            if (!other) continue;
            const dx = point.x - other.x;
            const dy = point.y - other.y;
            const distanceSquared = dx * dx + dy * dy;
            if (distanceSquared > cellSize * cellSize * 2) continue;
            const distance = Math.sqrt(distanceSquared) || 0.1;
            const force = Math.min(1.6, 420 / distanceSquared);
            point.vx += (dx / distance) * force;
            point.vy += (dy / distance) * force;
            other.vx -= (dx / distance) * force;
            other.vy -= (dy / distance) * force;
          }
        }
      }
    }

    for (const edge of data.edges) {
      const source = positions.get(edge.source_id);
      const target = positions.get(edge.target_id);
      if (!source || !target) continue;
      const dx = target.x - source.x;
      const dy = target.y - source.y;
      const distance = Math.sqrt(dx * dx + dy * dy) || 0.1;
      const force = (distance - 105) * 0.0025;
      source.vx += (dx / distance) * force;
      source.vy += (dy / distance) * force;
      target.vx -= (dx / distance) * force;
      target.vy -= (dy / distance) * force;
    }

    for (const point of positions.values()) {
      point.vx += (worldWidth / 2 - point.x) * 0.0008;
      point.vy += (worldHeight / 2 - point.y) * 0.0008;
      point.vx = Math.max(-maximumSpeed, Math.min(maximumSpeed, point.vx)) * 0.72;
      point.vy = Math.max(-maximumSpeed, Math.min(maximumSpeed, point.vy)) * 0.72;
      point.x += point.vx;
      point.y += point.vy;
    }
  }

  return positions;
}

export function GraphPanel() {
  const { state, dispatch } = useApp();
  const projectId = state.currentProjectId;
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<DragState | null>(null);
  const fittedRef = useRef(false);
  const loadedProjectRef = useRef<string | null>(null);
  const [graph, setGraph] = useState<GraphData>({ nodes: [], edges: [] });
  const [positions, setPositions] = useState<Map<string, Point>>(new Map());
  const [viewport, setViewport] = useState<Viewport>({ x: 0, y: 0, zoom: 1 });
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [palette, setPalette] = useState<Palette>(readPalette);
  const [scope, setScope] = useState<"answer" | "all">("answer");
  const positionsRef = useRef(positions);
  positionsRef.current = positions;
  const focusIds = useMemo(() => new Set(state.focusNodes), [state.focusNodes]);
  const answerScope = scope === "answer" && focusIds.size > 0;
  const selectedNodeId = state.selection?.id ?? null;
  const select = (id: string | null) =>
    dispatch({ type: "SET_SELECTION", payload: id ? { kind: "node", id } : null });

  useEffect(() => {
    const onTheme = () => setPalette(readPalette());
    window.addEventListener("researchos:theme", onTheme);
    return () => window.removeEventListener("researchos:theme", onTheme);
  }, []);

  const fitGraph = useCallback((points: Map<string, Point>) => {
    if (!points.size || !size.width || !size.height) return;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const point of points.values()) {
      minX = Math.min(minX, point.x);
      minY = Math.min(minY, point.y);
      maxX = Math.max(maxX, point.x);
      maxY = Math.max(maxY, point.y);
    }
    const graphWidth = Math.max(maxX - minX, 100);
    const graphHeight = Math.max(maxY - minY, 100);
    const zoom = Math.max(0.1, Math.min(
      (size.width - 80) / graphWidth,
      (size.height - 80) / graphHeight,
      1.8
    ));
    setViewport({
      zoom,
      x: size.width / 2 - ((minX + maxX) / 2) * zoom,
      y: size.height / 2 - ((minY + maxY) / 2) * zoom,
    });
  }, [size.height, size.width]);

  useEffect(() => {
    fittedRef.current = false;
    loadedProjectRef.current = null;
    setGraph({ nodes: [], edges: [] });
    setPositions(new Map());
    setViewport({ x: 0, y: 0, zoom: 1 });
    setSearch("");
    setTypeFilter("all");
    setLoading(true);
    setError("");
    setLastUpdated(null);
  }, [projectId]);

  useEffect(() => {
    let active = true;
    let inFlight = false;
    let lastRevision: number | null = null;

    const refresh = async (force: boolean) => {
      if (inFlight) return;
      inFlight = true;
      try {
        const stats = await api.graph.stats(projectId);
        if (!active) return;
        dispatch({ type: "SET_GRAPH_STATS", payload: stats });
        const changed = force || stats.revision !== lastRevision;
        if (changed) {
          // Load page by page; a revision change mid-load restarts on the next poll.
          const nodes: GraphNode[] = [];
          const edges: GraphEdge[] = [];
          let cursor: string | null = null;
          do {
            const page: GraphPage = await api.graph.page(projectId, cursor);
            if (!active) return;
            nodes.push(...page.nodes);
            edges.push(...page.edges);
            cursor = page.next_cursor;
            const loaded = new Set(nodes.map((node) => node.id));
            const partial: GraphData = {
              nodes: [...nodes],
              edges: edges.filter(
                (edge) => loaded.has(edge.source_id) && loaded.has(edge.target_id)
              ),
            };
            loadedProjectRef.current = projectId;
            setGraph(partial);
            setPositions((previous) => layoutGraph(partial, previous));
            setLoading(false);
          } while (cursor);
          setLastUpdated(Date.now());
        }
        lastRevision = stats.revision;
        setError("");
      } catch (reason: unknown) {
        if (!active) return;
        setError(reason instanceof Error ? reason.message : "Could not load graph data.");
      } finally {
        if (active) {
          setLoading(false);
          inFlight = false;
        }
      }
    };

    void refresh(true);
    const interval = window.setInterval(() => void refresh(false), REFRESH_INTERVAL_MS);
    return () => {
      active = false;
      window.clearInterval(interval);
    };
  }, [dispatch, projectId, refreshKey]);

  useEffect(() => {
    if (
      fittedRef.current ||
      loadedProjectRef.current !== projectId ||
      !positions.size ||
      !size.width ||
      !size.height
    ) return;
    fitGraph(positions);
    fittedRef.current = true;
  }, [fitGraph, positions, projectId, size.height, size.width]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const observer = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (rect) setSize({ width: rect.width, height: rect.height });
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  // The evidence behind the latest answer plus its direct neighbours.
  const answerNeighborhood = useMemo(() => {
    const ids = new Set(focusIds);
    for (const edge of graph.edges) {
      if (focusIds.has(edge.source_id)) ids.add(edge.target_id);
      if (focusIds.has(edge.target_id)) ids.add(edge.source_id);
    }
    return ids;
  }, [focusIds, graph.edges]);

  const visibleNodeIds = useMemo(() => {
    const ids = new Set<string>();
    for (const node of graph.nodes) {
      if (answerScope && !answerNeighborhood.has(node.id)) continue;
      if (typeFilter === "all" || node.node_type === typeFilter) ids.add(node.id);
    }
    return ids;
  }, [answerNeighborhood, answerScope, graph.nodes, typeFilter]);

  // A new answer brings the graph back to its evidence.
  useEffect(() => {
    if (state.focusNodes.length) setScope("answer");
  }, [state.focusNodes]);

  useEffect(() => {
    const all = positionsRef.current;
    if (!all.size) return;
    if (!answerScope) {
      fitGraph(all);
      return;
    }
    const subset = new Map<string, Point>();
    for (const id of answerNeighborhood) {
      const point = all.get(id);
      if (point) subset.set(id, point);
    }
    if (subset.size) fitGraph(subset);
    // Refit only when the scope or the answer changes, not on every layout tick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [answerScope, answerNeighborhood.size, state.focusNodes, fitGraph]);

  const degrees = useMemo(() => {
    const result = new Map<string, number>();
    for (const edge of graph.edges) {
      result.set(edge.source_id, (result.get(edge.source_id) ?? 0) + 1);
      result.set(edge.target_id, (result.get(edge.target_id) ?? 0) + 1);
    }
    return result;
  }, [graph.edges]);

  const neighbors = useMemo(() => {
    const result = new Set<string>();
    if (!selectedNodeId) return result;
    result.add(selectedNodeId);
    for (const edge of graph.edges) {
      if (edge.source_id === selectedNodeId) result.add(edge.target_id);
      if (edge.target_id === selectedNodeId) result.add(edge.source_id);
    }
    return result;
  }, [graph.edges, selectedNodeId]);

  const searchResults = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return [];
    return graph.nodes
      .filter((node) =>
        `${node.id} ${node.node_type} ${node.summary ?? ""} ${node.content}`.toLowerCase().includes(query)
      )
      .slice(0, 8);
  }, [graph.nodes, search]);

  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas || !size.width || !size.height) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(size.width * ratio);
    canvas.height = Math.round(size.height * ratio);
    const context = canvas.getContext("2d");
    if (!context) return;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, size.width, size.height);
    context.fillStyle = palette.bg;
    context.fillRect(0, 0, size.width, size.height);
    context.save();
    context.translate(viewport.x, viewport.y);
    context.scale(viewport.zoom, viewport.zoom);

    for (const edge of graph.edges) {
      if (!visibleNodeIds.has(edge.source_id) || !visibleNodeIds.has(edge.target_id)) continue;
      const source = positions.get(edge.source_id);
      const target = positions.get(edge.target_id);
      if (!source || !target) continue;
      const highlighted = selectedNodeId === edge.source_id || selectedNodeId === edge.target_id;
      const relation = (edge.relation_type || "").toLowerCase();
      const contradicts = relation.includes("contradict");
      context.strokeStyle = contradicts ? palette.contradicts : highlighted ? palette.edgeActive : palette.edge;
      context.lineWidth = (highlighted || contradicts ? 1.6 : 0.75) / viewport.zoom;
      context.setLineDash(relation.includes("supersed") ? [4 / viewport.zoom, 3 / viewport.zoom] : []);
      context.beginPath();
      context.moveTo(source.x, source.y);
      context.lineTo(target.x, target.y);
      context.stroke();
    }
    context.setLineDash([]);

    for (const node of graph.nodes) {
      if (!visibleNodeIds.has(node.id)) continue;
      const point = positions.get(node.id);
      if (!point) continue;
      const evidence = focusIds.has(node.id);
      const radius = Math.min(8, 3.2 + Math.sqrt(degrees.get(node.id) ?? 0) * 0.65) + (evidence ? 2 : 0);
      const selected = node.id === selectedNodeId;
      const hovered = node.id === hoveredNodeId;
      context.beginPath();
      context.arc(point.x, point.y, (selected || hovered ? radius + 3 : radius) / viewport.zoom, 0, Math.PI * 2);
      context.fillStyle = palette.nodes[nodeToken(node)];
      context.globalAlpha = selectedNodeId && !neighbors.has(node.id) ? 0.36 : 0.95;
      context.fill();
      context.globalAlpha = 1;
      if (selected || hovered || evidence) {
        context.strokeStyle = palette.selected;
        context.lineWidth = (evidence && !selected && !hovered ? 1.2 : 1.8) / viewport.zoom;
        context.stroke();
      }
      // Label hovered/selected nodes, and the answer's evidence when focused on it.
      if (selected || hovered || (answerScope && evidence)) {
        context.font = `${12 / viewport.zoom}px ${palette.font}`;
        context.fillStyle = palette.label;
        context.textAlign = "left";
        context.fillText(nodeLabel(node, 54), point.x + radius / viewport.zoom + 7 / viewport.zoom, point.y + 4 / viewport.zoom);
      }
    }

    context.restore();
  }, [answerScope, degrees, focusIds, graph.edges, graph.nodes, hoveredNodeId, neighbors, palette, positions, selectedNodeId, size.height, size.width, viewport, visibleNodeIds]);

  useEffect(() => {
    draw();
  }, [draw]);

  const nodeAt = useCallback((clientX: number, clientY: number): string | null => {
    const bounds = canvasRef.current?.getBoundingClientRect();
    if (!bounds) return null;
    const worldX = (clientX - bounds.left - viewport.x) / viewport.zoom;
    const worldY = (clientY - bounds.top - viewport.y) / viewport.zoom;
    let nearest: string | null = null;
    let nearestDistance = 13 / viewport.zoom;
    for (const node of graph.nodes) {
      if (!visibleNodeIds.has(node.id)) continue;
      const point = positions.get(node.id);
      if (!point) continue;
      const dx = point.x - worldX;
      const dy = point.y - worldY;
      const distance = Math.sqrt(dx * dx + dy * dy);
      if (distance < nearestDistance) {
        nearest = node.id;
        nearestDistance = distance;
      }
    }
    return nearest;
  }, [graph.nodes, positions, viewport, visibleNodeIds]);

  const onPointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = {
      pointerId: event.pointerId,
      nodeId: nodeAt(event.clientX, event.clientY),
      lastX: event.clientX,
      lastY: event.clientY,
      moved: false,
    };
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) {
      setHoveredNodeId(nodeAt(event.clientX, event.clientY));
      return;
    }
    const dx = event.clientX - drag.lastX;
    const dy = event.clientY - drag.lastY;
    if (Math.abs(dx) + Math.abs(dy) > 2) drag.moved = true;
    drag.lastX = event.clientX;
    drag.lastY = event.clientY;

    if (drag.nodeId) {
      const point = positions.get(drag.nodeId);
      if (point) {
        point.x += dx / viewport.zoom;
        point.y += dy / viewport.zoom;
        setPositions(new Map(positions));
      }
    } else {
      setViewport((current) => ({ ...current, x: current.x + dx, y: current.y + dy }));
    }
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    if (drag.nodeId && !drag.moved) select(drag.nodeId);
    dragRef.current = null;
  };

  const onWheel = (event: ReactWheelEvent<HTMLCanvasElement>) => {
    event.preventDefault();
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    const y = event.clientY - bounds.top;
    setViewport((current) => {
      const zoom = Math.max(0.18, Math.min(4, current.zoom * (event.deltaY < 0 ? 1.12 : 0.89)));
      return {
        zoom,
        x: x - ((x - current.x) / current.zoom) * zoom,
        y: y - ((y - current.y) / current.zoom) * zoom,
      };
    });
  };

  const zoomBy = (factor: number) => {
    const centerX = size.width / 2;
    const centerY = size.height / 2;
    setViewport((current) => {
      const zoom = Math.max(0.18, Math.min(4, current.zoom * factor));
      return {
        zoom,
        x: centerX - ((centerX - current.x) / current.zoom) * zoom,
        y: centerY - ((centerY - current.y) / current.zoom) * zoom,
      };
    });
  };

  const focusNode = (node: GraphNode) => {
    const point = positions.get(node.id);
    if (point) {
      setViewport((current) => ({
        ...current,
        x: size.width / 2 - point.x * current.zoom,
        y: size.height / 2 - point.y * current.zoom,
      }));
    }
    select(node.id);
    if (!answerNeighborhood.has(node.id)) setScope("all");
    setTypeFilter("all");
    setSearch("");
  };

  const types = Object.keys(state.graphStats?.type_distribution ?? {}).sort();
  const activeSelection = graph.nodes.find((node) => node.id === selectedNodeId);

  return (
    <section className="graph-panel" aria-label="Knowledge graph">
      <header className="graph-toolbar">
        <div className="graph-heading">
          <div className="graph-title">Knowledge graph</div>
          <div className="graph-subtitle">
            {answerScope
              ? <>Evidence behind the last answer: {focusIds.size} cited · {visibleNodeIds.size.toLocaleString()} shown</>
              : <>{graph.nodes.length.toLocaleString()} nodes · {graph.edges.length.toLocaleString()} connections</>}
            {lastUpdated && <span> · Updated {new Date(lastUpdated).toLocaleTimeString()}</span>}
          </div>
        </div>
        <div className="graph-controls">
          {focusIds.size > 0 && (
            <div className="graph-scope" role="group" aria-label="Graph scope">
              <button aria-pressed={scope === "answer"} onClick={() => setScope("answer")}>Last answer</button>
              <button aria-pressed={scope === "all"} onClick={() => setScope("all")}>Whole project</button>
            </div>
          )}
          <label className="graph-search">
            <span className="sr-only">Search graph nodes</span>
            <Search aria-hidden />
            <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Find a node…" />
          </label>
          <select
            className="graph-filter"
            aria-label="Filter by node type"
            value={typeFilter}
            onChange={(event) => setTypeFilter(event.target.value)}
          >
            <option value="all">All types</option>
            {types.map((type) => <option key={type} value={type}>{type}</option>)}
          </select>
          <button
            className="graph-action"
            onClick={() => setRefreshKey((key) => key + 1)}
            title="Refresh graph"
            aria-label="Refresh graph"
          >
            <RefreshCw aria-hidden />
          </button>
        </div>
        {searchResults.length > 0 && (
          <div className="graph-search-results" role="listbox" aria-label="Matching graph nodes">
            {searchResults.map((node) => (
              <button key={node.id} role="option" aria-selected={node.id === selectedNodeId} onClick={() => focusNode(node)}>
                <span className="graph-result-dot" style={{ backgroundColor: `var(--graph-${nodeToken(node)})` }} />
                <span className="graph-result-copy">
                  <strong>{nodeLabel(node, 72)}</strong>
                  <small>{node.node_type} · {node.id.slice(0, 14)}</small>
                </span>
              </button>
            ))}
          </div>
        )}
      </header>

      {error && (
        <div className="graph-error" role="alert">
          <span>{error} {graph.nodes.length > 0 ? "Showing the last loaded graph." : ""}</span>
          <button onClick={() => setRefreshKey((key) => key + 1)}>Retry</button>
        </div>
      )}

      <div className="graph-canvas-wrap" ref={containerRef}>
        <canvas
          ref={canvasRef}
          className="graph-canvas"
          aria-label="Interactive project knowledge graph. Drag to pan or move nodes, scroll to zoom, and select a node to inspect its evidence."
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={() => setHoveredNodeId(null)}
          onPointerCancel={() => { dragRef.current = null; }}
          onWheel={onWheel}
        />
        {loading && graph.nodes.length === 0 && (
          <div className="graph-overlay"><span className="spinner" /> Loading graph…</div>
        )}
        {!loading && graph.nodes.length === 0 && !error && (
          <div className="graph-empty">
            <div className="graph-empty-icon" aria-hidden>
              <Network width="100%" height="100%" strokeWidth={1.25} />
            </div>
            <strong>No graph nodes yet</strong>
            <span>Ingest a paper, add a note, or run research to build this project graph.</span>
          </div>
        )}
        <div className="graph-canvas-actions">
          <button onClick={() => zoomBy(1.25)} title="Zoom in" aria-label="Zoom in"><Plus aria-hidden /></button>
          <button onClick={() => zoomBy(0.8)} title="Zoom out" aria-label="Zoom out"><Minus aria-hidden /></button>
          <button onClick={() => fitGraph(positions)} title="Fit graph to view" aria-label="Fit graph to view">
            <Maximize aria-hidden />
          </button>
        </div>
        <div className="graph-legend" aria-label="Node type legend">
          {types.slice(0, 6).map((type) => (
            <span key={type}><i style={{ backgroundColor: `var(--graph-${typeToken(type)})` }} />{type}</span>
          ))}
          {types.length > 6 && <span>+{types.length - 6} types</span>}
        </div>
        <div className="graph-help">Drag to pan · drag a node to move · scroll to zoom</div>
      </div>

      {activeSelection && (
        <div className="graph-selection">
          <span className="graph-selection-dot" style={{ backgroundColor: `var(--graph-${nodeToken(activeSelection)})` }} />
          <span className="graph-selection-text">
            <strong>{nodeLabel(activeSelection, 100)}</strong>
            <small>{activeSelection.node_type} · {activeSelection.status}</small>
          </span>
          <button onClick={() => select(null)} aria-label="Clear selected graph node"><X size={14} aria-hidden /></button>
        </div>
      )}
    </section>
  );
}
