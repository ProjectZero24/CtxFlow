use std::collections::HashMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use ctxflow_core::{EdgeInput, Graph as CoreGraph, GraphConfig, NodeInput, OPEN_END, now_micros};

fn to_python_error(error: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(error.to_string())
}

#[pyclass(name = "Graph")]
struct PyGraph {
    graph: CoreGraph,
}

#[pymethods]
impl PyGraph {
    #[new]
    #[pyo3(signature = (degree_cap=None))]
    fn new(degree_cap: Option<u32>) -> Self {
        Self {
            graph: CoreGraph::new(GraphConfig {
                degree_cap,
                ..GraphConfig::default()
            }),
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
        let mut input = NodeInput::new(key).with_type(node_type).with_importance(importance);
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
        self.graph.upsert_edge(&input).map_err(to_python_error)?;
        Ok(true)
    }

    fn remove_node(&mut self, key: &str) -> bool {
        self.graph.remove_node(key)
    }

    #[pyo3(signature = (source, target, relation=None))]
    fn remove_edge(&mut self, source: &str, target: &str, relation: Option<&str>) -> usize {
        self.graph.remove_edge(source, target, relation)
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
