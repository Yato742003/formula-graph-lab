use std::panic::{catch_unwind, AssertUnwindSafe};

use fgl_egraph_core::{
    check_lowered_equivalence as core_check, IrNode, SeedFlags, MAX_WITNESS_ENODES,
    MAX_WITNESS_ITERATIONS,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type RawIrNode = (String, Vec<usize>, Option<String>, Option<SeedFlags>);

#[pyfunction]
fn check_lowered_equivalence<'py>(
    py: Python<'py>,
    nodes: Vec<RawIrNode>,
    roots: Vec<usize>,
    is_equation: bool,
    max_iterations: usize,
    max_nodes: usize,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    if max_iterations > MAX_WITNESS_ITERATIONS {
        return Err(PyValueError::new_err("max_iterations exceeds 64"));
    }
    if max_nodes > MAX_WITNESS_ENODES {
        return Err(PyValueError::new_err("max_nodes exceeds 20000"));
    }
    if nodes.len() > MAX_WITNESS_ENODES {
        return Err(PyValueError::new_err("nodes count exceeds 20000"));
    }
    let expected_roots = if is_equation { 4 } else { 2 };
    if roots.len() != expected_roots {
        return Err(PyValueError::new_err("invalid roots length"));
    }
    if nodes.is_empty() {
        return Err(PyValueError::new_err("nodes must be non-empty"));
    }
    if roots.iter().any(|&r| r >= nodes.len()) {
        return Err(PyValueError::new_err("root index out of bounds"));
    }

    let mut ir_nodes = Vec::with_capacity(nodes.len());
    for (idx, (op, children, value, seed_flags)) in nodes.into_iter().enumerate() {
        if op.is_empty() {
            return Err(PyValueError::new_err("empty node op"));
        }
        if children.iter().any(|&c| c >= idx) {
            return Err(PyValueError::new_err("child index must be topological (< node index)"));
        }
        ir_nodes.push(IrNode {
            op,
            children,
            value,
            seed_flags,
        });
    }

    if max_nodes == 0 {
        return Ok(None);
    }

    let result = py.detach(|| {
        catch_unwind(AssertUnwindSafe(|| {
            core_check(&ir_nodes, &roots, is_equation, max_iterations, max_nodes)
        }))
    });

    let Some(witness) = result.ok().flatten() else {
        return Ok(None);
    };

    let witness_dict = PyDict::new(py);
    witness_dict.set_item("method", witness.method)?;
    witness_dict.set_item("difference", witness.difference)?;
    witness_dict.set_item("iterations", witness.iterations)?;
    witness_dict.set_item("eclasses", witness.eclasses)?;
    witness_dict.set_item("enodes", witness.enodes)?;
    let rules = PyList::new(py, &witness.rules_applied)?;
    witness_dict.set_item("rules_applied", rules)?;

    let out = PyDict::new(py);
    out.set_item("outcome", "supported")?;
    out.set_item("witness", witness_dict)?;
    Ok(Some(out))
}

#[pymodule]
fn fgl_egraph_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(check_lowered_equivalence, m)?)?;
    Ok(())
}
