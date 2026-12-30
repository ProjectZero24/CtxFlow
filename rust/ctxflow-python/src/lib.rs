use std::collections::HashMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use ctxflow_core::{
    now_micros, Category, EdgeInput, EdgeView, Graph as CoreGraph, GraphConfig, Layer, NodeInput,
    OPEN_END,
};

type EdgeTuple = (
    String,
    String,
    String,
    f32,
    f32,
    String,
    i64,
    i64,
    String,
);

fn to_python_error(error: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(error.to_string())
}

#[pyclass(name = "Graph")]
struct PyGraph {
    graph: CoreGraph,
}

impl PyGraph {
    fn edge_tuple(&self, view: EdgeView) -> Option<EdgeTuple> {
        let src = self.graph.key(view.src)?;
        let dst = self.graph.key(view.dst)?;
        let relation = self.graph.relation_name(view.relation)?;
        let origin = self.graph.origin_name(view.origin).unwrap_or_else(|| "rule".into());
        Some((
            src.to_string(),
            dst.to_string(),
            relation,
            view.weight,
            view.confidence,
            origin,
            view.valid_from,
            view.valid_to,
            view.layer.as_str().to_string(),
        ))
    }

    fn map_edges(&self, edges: Vec<EdgeView>) -> Vec<EdgeTuple> {
        edges
            .into_iter()
            .filter_map(|view| self.edge_tuple(view))
            .collect()
    }
}

#[pymethods]
impl PyGraph {
    #[new]
    #[pyo3(signature = (degree_cap=None, min_inferred_causal_confidence=None))]
    fn new(
        degree_cap: Option<u32>,
        min_inferred_causal_confidence: Option<f32>,
    ) -> Self {
        let mut config = GraphConfig {
            degree_cap,
            ..GraphConfig::default()
        };
        if let Some(confidence) = min_inferred_causal_confidence {
            config.min_inferred_causal_confidence = confidence;
        }
        Self {
            graph: CoreGraph::new(config),
        }
    }

    #[pyo3(signature = (key, created_at=None, valid_from=None, valid_to=None, node_type="generic", importance=0.5))]
    fn add_node(
        &mut self,
        key: String,
        created_at: Option<i64>,
        valid_from: Option<i64>,
        valid_to: Option<i64>,
        node_type: &str,
        importance: f32,
    ) -> PyResult<()> {
        let timestamp = created_at.unwrap_or_else(now_micros);
        let mut input = NodeInput::new(key)
            .with_type(node_type)
            .with_importance(importance);
        input.created_at = timestamp;
        input.valid_from = valid_from.unwrap_or(timestamp);
        input.valid_to = valid_to.unwrap_or(OPEN_END);
        self.graph.upsert_node(&input).map_err(to_python_error)?;
        Ok(())
    }

    #[pyo3(signature = (source, target, relation="related_to", weight=1.0, confidence=1.0, origin="rule", valid_from=None, valid_to=None))]
    fn add_edge(
        &mut self,
        source: String,
        target: String,
        relation: &str,
        weight: f32,
        confidence: f32,
        origin: &str,
        valid_from: Option<i64>,
        valid_to: Option<i64>,
    ) -> PyResult<bool> {
        if !self.graph.has_node(&source) || !self.graph.has_node(&target) {
            return Ok(false);
        }
        let mut input = EdgeInput::new(source, target, relation)
            .with_weight(weight)
            .with_confidence(confidence)
            .with_origin(origin);
        input.valid_from = valid_from.unwrap_or_else(now_micros);
        input.valid_to = valid_to.unwrap_or(OPEN_END);
        let replaced = self.graph.upsert_edge(&input).map_err(to_python_error)?;
        // Preserve the historical binding contract (True = edge accepted and
        // present); replacement is observable through edge queries.
        let _ = replaced;
        Ok(true)
    }

    fn remove_node(&mut self, key: &str) -> bool {
        self.graph.remove_node(key)
    }

    #[pyo3(signature = (source, target, relation=None))]
    fn remove_edge(&mut self, source: &str, target: &str, relation: Option<&str>) -> usize {
        self.graph.remove_edge(source, target, relation)
    }

    fn has_node(&self, key: &str) -> bool {
        self.graph.has_node(key)
    }

    #[pyo3(signature = (source, target, relation=None))]
    fn has_edge(&self, source: &str, target: &str, relation: Option<&str>) -> bool {
        self.graph.has_edge(source, target, relation)
    }

    fn out_degree(&self, key: &str) -> usize {
        self.graph.out_degree(key)
    }

    fn in_degree(&self, key: &str) -> usize {
        self.graph.in_degree(key)
    }

    fn edges_from(&self, key: &str) -> Vec<EdgeTuple> {
        self.map_edges(self.graph.out_edges(key, None))
    }

    fn edges_to(&self, key: &str) -> Vec<EdgeTuple> {
        self.map_edges(self.graph.in_edges(key, None))
    }

    fn edges_between(&self, source: &str, target: &str) -> Vec<EdgeTuple> {
        self.map_edges(self.graph.edges_between(source, target))
    }

    /// Register a relation in a layer so its edges are routed to that layer.
    #[pyo3(signature = (name, layer, category=None, description=""))]
    fn register_relation(
        &mut self,
        name: &str,
        layer: &str,
        category: Option<&str>,
        description: &str,
    ) -> PyResult<()> {
        let layer = Layer::parse(layer).ok_or_else(|| {
            PyValueError::new_err(format!(
                "unknown layer {layer:?}; expected temporal, provenance, causal or entity"
            ))
        })?;
        let category = match category {
            Some(value) => Some(Category::parse(value).ok_or_else(|| {
                PyValueError::new_err(format!(
                    "unknown category {value:?}; expected provenance, contradiction, structural or research"
                ))
            })?),
            None => None,
        };
        self.graph
            .register_relation(name, layer, category, description)
            .map_err(to_python_error)?;
        Ok(())
    }

    /// Layer a relation is routed to, or ``None`` for unregistered relations.
    fn relation_layer(&self, name: &str) -> Option<String> {
        let id = self.graph.relation_id(name)?;
        self.graph.relation(id).map(|spec| spec.layer.as_str().to_string())
    }

    fn layer_counts(&self) -> HashMap<String, usize> {
        Layer::ALL
            .into_iter()
            .map(|layer| {
                (
                    layer.as_str().to_string(),
                    self.graph.layer_edge_count(layer),
                )
            })
            .collect()
    }

    #[pyo3(signature = (key, max_depth=3))]
    fn bfs_distances(&self, key: &str, max_depth: u32) -> HashMap<String, u32> {
        let distances = self.graph.bfs_distances(key, max_depth, &[]);
        let mut result = HashMap::with_capacity(distances.len());
        for (node_id, distance) in distances {
            if let Some(node_key) = self.graph.key(node_id) {
                result.insert(node_key.to_string(), distance);
            }
        }
        result
    }

    fn trace_provenance(&self, key: &str, max_depth: u32) -> Vec<String> {
        self.graph
            .trace_provenance(key, max_depth)
            .map(|chain| {
                chain
                    .steps
                    .iter()
                    .filter_map(|step| self.graph.key(step.node))
                    .map(|key| key.to_string())
                    .collect()
            })
            .unwrap_or_default()
    }

    fn compact(&mut self) {
        self.graph.compact();
    }

    #[getter]
    fn node_count(&self) -> usize {
        self.graph.node_count()
    }

    #[getter]
    fn edge_count(&self) -> usize {
        self.graph.edge_count()
    }

    fn heap_bytes(&self) -> usize {
        self.graph.heap_bytes()
    }

    fn bulk_load(
        &mut self,
        nodes: Vec<(String, i64)>,
        edges: Vec<(String, String, String)>,
    ) -> PyResult<()> {
        for (key, timestamp) in nodes {
            let mut input = NodeInput::new(key).at(timestamp);
            input.valid_to = OPEN_END;
            self.graph.upsert_node(&input).map_err(to_python_error)?;
        }
        for (source, target, relation) in edges {
            let mut input = EdgeInput::new(source, target, relation);
            input.valid_from = 0;
            input.valid_to = OPEN_END;
            self.graph.upsert_edge(&input).map_err(to_python_error)?;
        }
        Ok(())
    }
}

#[pymodule]
fn _ctxflow_rust(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<PyGraph>()?;
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
