mod lang;
mod rules;

use std::collections::{BTreeSet, HashSet};
use std::time::Duration;

use egg::{Analysis, EGraph, Id, Language, Runner, StopReason, Symbol};
use num_rational::BigRational;

pub use lang::SeedFlags;
use lang::{EClassData, MathAnalysis, MathExpr};
use rules::cached_rules;

pub const MAX_WITNESS_ITERATIONS: usize = 64;
pub const MAX_WITNESS_ECLASSES: usize = 10_000;
pub const MAX_WITNESS_ENODES: usize = 20_000;
pub const MAX_WITNESS_RULES: usize = 64;

const BUILTIN_CALLS: &[&str] = &[
    "abs", "sin", "cos", "tan", "sinh", "cosh", "tanh", "floor", "ceil", "round", "exp", "sqrt",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct IrNode {
    pub op: String,
    pub children: Vec<usize>,
    pub value: Option<String>,
    pub seed_flags: Option<SeedFlags>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Witness {
    pub method: String,
    pub difference: String,
    pub iterations: usize,
    pub eclasses: usize,
    pub enodes: usize,
    pub rules_applied: Vec<String>,
}

pub fn is_valid_rule_name(rule: &str) -> bool {
    let bytes = rule.as_bytes();
    (1..=48).contains(&bytes.len())
        && bytes[0].is_ascii_lowercase()
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_')
}

fn ir_node_to_math_expr(node: &IrNode, id_map: &[Id]) -> Option<MathExpr> {
    let ch = &node.children;
    match node.op.as_str() {
        "num" => {
            if !ch.is_empty() {
                return None;
            }
            let raw = node.value.as_deref()?;
            let val = raw.parse::<BigRational>().ok()?;
            Some(MathExpr::Num(val))
        }
        "const" => {
            if !ch.is_empty() || node.value.as_deref() != Some("pi") {
                return None;
            }
            Some(MathExpr::ConstPi)
        }
        "zero_elem" => {
            if !ch.is_empty() || node.value.is_some() {
                return None;
            }
            Some(MathExpr::ZeroElem)
        }
        "sym" => {
            if !ch.is_empty() {
                return None;
            }
            let name = node.value.as_deref().filter(|s| !s.is_empty())?;
            Some(MathExpr::Sym(Symbol::from(name)))
        }
        "neg" => (ch.len() == 1 && node.value.is_none())
            .then(|| MathExpr::Neg([id_map[ch[0]]])),
        "add" => (ch.len() == 2 && node.value.is_none())
            .then(|| MathExpr::Add([id_map[ch[0]], id_map[ch[1]]])),
        "mul" => (ch.len() == 2 && node.value.is_none())
            .then(|| MathExpr::Mul([id_map[ch[0]], id_map[ch[1]]])),
        "div" => (ch.len() == 2 && node.value.is_none())
            .then(|| MathExpr::Div([id_map[ch[0]], id_map[ch[1]]])),
        "pow" => (ch.len() == 2 && node.value.is_none())
            .then(|| MathExpr::Pow([id_map[ch[0]], id_map[ch[1]]])),
        "transpose" => (ch.len() == 1 && node.value.is_none())
            .then(|| MathExpr::Transpose([id_map[ch[0]]])),
        "exp" if ch.len() == 1 && node.value.is_none() => Some(MathExpr::Exp([id_map[ch[0]]])),
        "sqrt" if ch.len() == 1 && node.value.is_none() => Some(MathExpr::Sqrt([id_map[ch[0]]])),
        "log" => (ch.len() == 1 && node.value.is_none())
            .then(|| MathExpr::Log([id_map[ch[0]]])),
        op if op.starts_with("call:") && op.len() > "call:".len() && node.value.is_none() => {
            let children: Box<[Id]> = ch.iter().map(|&idx| id_map[idx]).collect();
            Some(MathExpr::Call(Symbol::from(op), children))
        }
        op if BUILTIN_CALLS.contains(&op) && node.value.is_none() => {
            let children: Box<[Id]> = ch.iter().map(|&idx| id_map[idx]).collect();
            Some(MathExpr::Call(Symbol::from(op), children))
        }
        _ => None,
    }
}

fn checked_add(
    egraph: &mut EGraph<MathExpr, MathAnalysis>,
    expr: MathExpr,
    max_nodes: usize,
) -> Option<Id> {
    let mut probe = expr.clone();
    if egraph.lookup(&mut probe).is_none() && egraph.total_size() >= max_nodes {
        return None;
    }
    Some(egraph.add(expr))
}

fn collect_nonzero_denominators(
    egraph: &EGraph<MathExpr, MathAnalysis>,
    roots: [Id; 4],
) -> Vec<Id> {
    fn walk(
        egraph: &EGraph<MathExpr, MathAnalysis>,
        eid: Id,
        visited: &mut HashSet<Id>,
        denominators: &mut Vec<Id>,
    ) {
        if denominators.len() >= 6 {
            return;
        }
        let r = egraph.find(eid);
        if !visited.insert(r) {
            return;
        }
        for node in &egraph[r].nodes {
            if let MathExpr::Div([_, den_raw]) = node {
                let den = egraph.find(*den_raw);
                let d_data = &egraph[den].data;
                if d_data.is_nonzero
                    && d_data.is_commutative == Some(true)
                    && !denominators.contains(&den)
                {
                    denominators.push(den);
                    if denominators.len() >= 6 {
                        return;
                    }
                }
            }
            for &child in node.children() {
                walk(egraph, child, visited, denominators);
                if denominators.len() >= 6 {
                    return;
                }
            }
        }
    }

    let mut visited = HashSet::new();
    let mut denominators = Vec::new();
    for root in roots {
        walk(egraph, root, &mut visited, &mut denominators);
    }
    denominators
}

fn any_converged(egraph: &EGraph<MathExpr, MathAnalysis>, pairs: &[(Id, Id)]) -> bool {
    pairs
        .iter()
        .any(|&(a, b)| egraph.find(a) == egraph.find(b))
}

fn match_extra_rule(
    egraph: &EGraph<MathExpr, MathAnalysis>,
    targets: &[(Id, Id)],
    transpose_pairs: &[(Id, Id)],
    scaled_pairs: &[(Id, Id)],
) -> Option<Option<&'static str>> {
    if any_converged(egraph, targets) {
        Some(None)
    } else if any_converged(egraph, transpose_pairs) {
        Some(Some("eq_transpose_both_sides"))
    } else if any_converged(egraph, scaled_pairs) {
        Some(Some("nonzero_factor_rescale"))
    } else {
        None
    }
}

fn build_witness(
    egraph: &EGraph<MathExpr, MathAnalysis>,
    iterations: usize,
    mut rule_set: BTreeSet<String>,
    extra_rule: Option<&'static str>,
) -> Option<Witness> {
    if let Some(extra) = extra_rule {
        if is_valid_rule_name(extra) {
            rule_set.insert(extra.to_string());
        }
    }
    let rules_applied: Vec<String> = rule_set.into_iter().take(MAX_WITNESS_RULES).collect();
    let eclasses = egraph.number_of_classes();
    let enodes = egraph.total_number_of_nodes();
    if iterations > MAX_WITNESS_ITERATIONS
        || !(1..=MAX_WITNESS_ECLASSES).contains(&eclasses)
        || !(1..=MAX_WITNESS_ENODES).contains(&enodes)
        || rules_applied.len() > MAX_WITNESS_RULES
    {
        return None;
    }
    Some(Witness {
        method: "egraph_equality_saturation".to_string(),
        difference: "0".to_string(),
        iterations,
        eclasses,
        enodes,
        rules_applied,
    })
}

/// Run bounded single-threaded equality saturation over flat lowered IR.
pub fn check_lowered_equivalence(
    nodes: &[IrNode],
    roots: &[usize],
    is_equation: bool,
    max_iterations: usize,
    max_nodes: usize,
) -> Option<Witness> {
    if max_nodes == 0 || nodes.is_empty() {
        return None;
    }
    let effective_max_nodes = max_nodes.min(MAX_WITNESS_ENODES);
    let effective_max_iters = max_iterations.min(MAX_WITNESS_ITERATIONS);
    if nodes.len() > effective_max_nodes {
        return None;
    }
    let expected_roots = if is_equation { 4 } else { 2 };
    if roots.len() != expected_roots || roots.iter().any(|&r| r >= nodes.len()) {
        return None;
    }

    let mut egraph = EGraph::<MathExpr, MathAnalysis>::default();
    let mut id_map = Vec::with_capacity(nodes.len());

    for (idx, node) in nodes.iter().enumerate() {
        if node.children.iter().any(|&c| c >= idx) {
            return None;
        }
        let expr = ir_node_to_math_expr(node, &id_map)?;
        let eid = checked_add(&mut egraph, expr, effective_max_nodes)?;
        if let Some(seed) = node.seed_flags {
            let canon = egraph.find(eid);
            let seed_data = EClassData::from_seed(seed);
            let mut merged = egraph[canon].data.clone();
            if egraph.analysis.merge(&mut merged, seed_data).0 {
                egraph.set_analysis_data(canon, merged);
            }
        }
        id_map.push(eid);
    }
    egraph.rebuild();

    let (targets, transpose_pairs, scaled_pairs) = if is_equation {
        let [l1, r1, l2, r2] = [
            id_map[roots[0]],
            id_map[roots[1]],
            id_map[roots[2]],
            id_map[roots[3]],
        ];
        let neg_r1 = checked_add(&mut egraph, MathExpr::Neg([r1]), effective_max_nodes)?;
        let res1 = checked_add(&mut egraph, MathExpr::Add([l1, neg_r1]), effective_max_nodes)?;
        let neg_res1 = checked_add(&mut egraph, MathExpr::Neg([res1]), effective_max_nodes)?;
        let neg_r2 = checked_add(&mut egraph, MathExpr::Neg([r2]), effective_max_nodes)?;
        let res2 = checked_add(&mut egraph, MathExpr::Add([l2, neg_r2]), effective_max_nodes)?;
        let neg_res2 = checked_add(&mut egraph, MathExpr::Neg([res2]), effective_max_nodes)?;

        let targets = vec![(res1, res2), (res1, neg_res2)];
        let transpose_pairs = if egraph[res1].data.is_commutative != Some(true)
            || egraph[res2].data.is_commutative != Some(true)
        {
            let t_res1 =
                checked_add(&mut egraph, MathExpr::Transpose([res1]), effective_max_nodes)?;
            vec![(t_res1, res2), (t_res1, neg_res2)]
        } else {
            vec![]
        };

        let denoms = collect_nonzero_denominators(&egraph, [l1, r1, l2, r2]);
        let mut scaled_pairs = Vec::with_capacity(denoms.len() * 4);
        for den in denoms {
            let s2 = checked_add(&mut egraph, MathExpr::Mul([den, res2]), effective_max_nodes)?;
            let s1 = checked_add(&mut egraph, MathExpr::Mul([den, res1]), effective_max_nodes)?;
            scaled_pairs.extend([
                (s2, res1),
                (s2, neg_res1),
                (s1, res2),
                (s1, neg_res2),
            ]);
        }
        egraph.rebuild();
        (targets, transpose_pairs, scaled_pairs)
    } else {
        (
            vec![(id_map[roots[0]], id_map[roots[1]])],
            vec![],
            vec![],
        )
    };

    if let Some(extra_rule) =
        match_extra_rule(&egraph, &targets, &transpose_pairs, &scaled_pairs)
    {
        return build_witness(&egraph, 0, BTreeSet::new(), extra_rule);
    }
    if effective_max_iters == 0 {
        return None;
    }

    let mut all_pairs = Vec::with_capacity(targets.len() + transpose_pairs.len() + scaled_pairs.len());
    all_pairs.extend_from_slice(&targets);
    all_pairs.extend_from_slice(&transpose_pairs);
    all_pairs.extend_from_slice(&scaled_pairs);

    let mut runner = Runner::<MathExpr, MathAnalysis>::default()
        .with_egraph(egraph)
        .with_iter_limit(effective_max_iters)
        .with_node_limit(effective_max_nodes)
        .with_time_limit(Duration::from_secs(2))
        .with_hook(move |r| {
            if any_converged(&r.egraph, &all_pairs) {
                Err("converged".to_string())
            } else {
                Ok(())
            }
        })
        .run(cached_rules());

    if !runner.egraph.clean {
        runner.egraph.rebuild();
    }

    let extra_rule = match_extra_rule(
        &runner.egraph,
        &targets,
        &transpose_pairs,
        &scaled_pairs,
    )?;

    let iterations = if matches!(runner.stop_reason, Some(StopReason::Other(_))) {
        runner.iterations.len().saturating_sub(1)
    } else {
        runner.iterations.len()
    };

    let mut rule_set = BTreeSet::new();
    for iter in &runner.iterations {
        for (sym, &count) in &iter.applied {
            if count > 0 {
                let name = sym.as_str();
                if is_valid_rule_name(name) {
                    rule_set.insert(name.to_string());
                }
            }
        }
    }

    build_witness(&runner.egraph, iterations, rule_set, extra_rule)
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn ir_num(val: &str) -> IrNode {
        IrNode {
            op: "num".to_string(),
            children: vec![],
            value: Some(val.to_string()),
            seed_flags: None,
        }
    }

    fn ir_sym(name: &str, seed: Option<SeedFlags>) -> IrNode {
        IrNode {
            op: "sym".to_string(),
            children: vec![],
            value: Some(name.to_string()),
            seed_flags: seed,
        }
    }

    fn ir_op(op: &str, children: Vec<usize>) -> IrNode {
        IrNode {
            op: op.to_string(),
            children,
            value: None,
            seed_flags: None,
        }
    }

    const SCALAR_REAL: Option<SeedFlags> = Some((Some(true), false, false, false, true));
    const SCALAR_POS: Option<SeedFlags> = Some((Some(true), true, true, true, true));
    const SCALAR_NZ: Option<SeedFlags> = Some((Some(true), true, false, false, true));
    const MATRIX_REAL: Option<SeedFlags> = Some((Some(false), false, false, false, true));

    #[test]
    fn matrix_non_commutativity_and_transpose_identities() {
        // A * B != B * A
        let nodes = vec![
            ir_sym("A", MATRIX_REAL),
            ir_sym("B", MATRIX_REAL),
            ir_op("mul", vec![0, 1]),
            ir_op("mul", vec![1, 0]),
        ];
        assert!(check_lowered_equivalence(&nodes, &[2, 3], false, 12, 2000).is_none());

        // (A * B)^T == B^T * A^T
        let t_nodes = vec![
            ir_sym("A", MATRIX_REAL),
            ir_sym("B", MATRIX_REAL),
            ir_op("mul", vec![0, 1]),
            ir_op("transpose", vec![2]),
            ir_op("transpose", vec![1]),
            ir_op("transpose", vec![0]),
            ir_op("mul", vec![4, 5]),
        ];
        let w = check_lowered_equivalence(&t_nodes, &[3, 6], false, 12, 2000).expect("equiv");
        assert!(w.rules_applied.contains(&"transpose_mul".to_string()));
    }

    #[test]
    fn guarded_division_log_sqrt_and_zero_pow_fail_closed() {
        // x / x != 1 when x is only real (not nonzero)
        let nodes_real = vec![
            ir_sym("x", SCALAR_REAL),
            ir_op("div", vec![0, 0]),
            ir_num("1"),
        ];
        assert!(check_lowered_equivalence(&nodes_real, &[1, 2], false, 12, 2000).is_none());

        // x / x == 1 when x is nonzero
        let nodes_nz = vec![
            ir_sym("x", SCALAR_NZ),
            ir_op("div", vec![0, 0]),
            ir_num("1"),
        ];
        assert!(check_lowered_equivalence(&nodes_nz, &[1, 2], false, 12, 2000).is_some());

        // 0^0 must NOT fold to 1
        let zero_pow = vec![
            ir_num("0"),
            ir_op("pow", vec![0, 0]),
            ir_num("1"),
        ];
        assert!(check_lowered_equivalence(&zero_pow, &[1, 2], false, 12, 2000).is_none());

        // log(a / b) == log(a) - log(b) only when positive
        let log_pos = vec![
            ir_sym("a", SCALAR_POS),
            ir_sym("b", SCALAR_POS),
            ir_op("div", vec![0, 1]),
            ir_op("log", vec![2]),
            ir_op("log", vec![0]),
            ir_op("log", vec![1]),
            ir_op("neg", vec![5]),
            ir_op("add", vec![4, 6]),
        ];
        assert!(check_lowered_equivalence(&log_pos, &[3, 7], false, 12, 2000).is_some());
    }

    #[test]
    fn equation_transpose_and_nonzero_rescale_work() {
        // Q = X * W vs Q^T = W^T * X^T
        let eq_t = vec![
            ir_sym("Q", MATRIX_REAL),
            ir_sym("X", MATRIX_REAL),
            ir_sym("W", MATRIX_REAL),
            ir_op("mul", vec![1, 2]),
            ir_op("transpose", vec![0]),
            ir_op("transpose", vec![2]),
            ir_op("transpose", vec![1]),
            ir_op("mul", vec![5, 6]),
        ];
        let w = check_lowered_equivalence(&eq_t, &[0, 3, 4, 7], true, 12, 2000).expect("eq t");
        assert!(w.rules_applied.contains(&"eq_transpose_both_sides".to_string()));

        // v = mu + Delta * k vs (v - mu) / Delta = k
        let eq_3dgs = vec![
            ir_sym("v", SCALAR_REAL),
            ir_sym("mu", SCALAR_REAL),
            ir_sym("Delta", SCALAR_POS),
            ir_sym("k", SCALAR_REAL),
            ir_op("mul", vec![2, 3]),
            ir_op("add", vec![1, 4]),
            ir_op("neg", vec![1]),
            ir_op("add", vec![0, 6]),
            ir_op("div", vec![7, 2]),
        ];
        let w2 =
            check_lowered_equivalence(&eq_3dgs, &[0, 5, 8, 3], true, 12, 2000).expect("3dgs");
        assert!(w2.rules_applied.contains(&"nonzero_factor_rescale".to_string()));
    }

    #[test]
    fn invalid_ir_bounds_fail_closed() {
        // Cycle / non-topological child index must return None
        let bad = vec![ir_op("neg", vec![0])];
        assert!(check_lowered_equivalence(&bad, &[0, 0], false, 12, 2000).is_none());

        // Bad rational value
        let bad_num = vec![ir_num("1/0"), ir_num("1")];
        assert!(check_lowered_equivalence(&bad_num, &[0, 1], false, 12, 2000).is_none());
    }

    #[test]
    fn const_fold_caps_and_domain_guards_are_strict() {
        // |exp| > 12 must NOT constant-fold
        let exp13 = vec![ir_num("2"), ir_num("13"), ir_op("pow", vec![0, 1]), ir_num("8192")];
        assert!(check_lowered_equivalence(&exp13, &[2, 3], false, 12, 2000).is_none());

        // >128-bit product must NOT fold (2^65 * 2^65 = 2^130 > 128 bits)
        let p65 = "36893488147419103232";
        let p130 = "1361129467683753853853498429727072845824";
        let big_mul = vec![ir_num(p65), ir_op("mul", vec![0, 0]), ir_num(p130)];
        assert!(check_lowered_equivalence(&big_mul, &[1, 2], false, 12, 2000).is_none());

        // sqrt(x^2) == x requires non_negative
        let sqrt_real = vec![
            ir_sym("x", SCALAR_REAL),
            ir_num("2"),
            ir_op("pow", vec![0, 1]),
            ir_op("sqrt", vec![2]),
        ];
        assert!(check_lowered_equivalence(&sqrt_real, &[3, 0], false, 12, 2000).is_none());
        let sqrt_nonneg = vec![
            ir_sym("x", Some((Some(true), false, false, true, true))),
            ir_num("2"),
            ir_op("pow", vec![0, 1]),
            ir_op("sqrt", vec![2]),
        ];
        assert!(check_lowered_equivalence(&sqrt_nonneg, &[3, 0], false, 12, 2000).is_some());

        // exp(log(x)) == x requires positive
        let exp_log_real = vec![
            ir_sym("x", SCALAR_REAL),
            ir_op("log", vec![0]),
            ir_op("exp", vec![1]),
        ];
        assert!(check_lowered_equivalence(&exp_log_real, &[2, 0], false, 12, 2000).is_none());
    }

    proptest! {
        #[test]
        fn proptest_scalar_linear_identities_hold_and_respect_witness_bounds(
            a in -20i64..=20,
            b in -20i64..=20,
            c in 1i64..=20,
        ) {
            // (a*x + b*x) + c*x - c*x == (a + b)*x
            let nodes = vec![
                ir_num(&a.to_string()),
                ir_num(&b.to_string()),
                ir_num(&c.to_string()),
                ir_sym("x", SCALAR_REAL),
                ir_op("mul", vec![0, 3]),
                ir_op("mul", vec![1, 3]),
                ir_op("add", vec![4, 5]),
                ir_op("mul", vec![2, 3]),
                ir_op("neg", vec![7]),
                ir_op("add", vec![6, 7]),
                ir_op("add", vec![9, 8]),
                ir_op("add", vec![0, 1]),
                ir_op("mul", vec![11, 3]),
            ];
            let w = check_lowered_equivalence(&nodes, &[10, 12], false, 12, 2000)
                .expect("linear + cancel + distributivity must hold");
            prop_assert!(w.iterations <= MAX_WITNESS_ITERATIONS);
            prop_assert!((1..=MAX_WITNESS_ECLASSES).contains(&w.eclasses));
            prop_assert!((1..=MAX_WITNESS_ENODES).contains(&w.enodes));
            prop_assert!(w.rules_applied.len() <= MAX_WITNESS_RULES);
            for r in &w.rules_applied {
                prop_assert!(is_valid_rule_name(r));
            }
        }

        #[test]
        fn proptest_matrix_order_never_equates_ab_to_ba(
            a_comm in proptest::bool::ANY,
            b_comm in proptest::bool::ANY,
        ) {
            let seed_a = Some((Some(a_comm), false, false, false, true));
            let seed_b = Some((Some(b_comm), false, false, false, true));
            let nodes = vec![
                ir_sym("A", seed_a),
                ir_sym("B", seed_b),
                ir_op("mul", vec![0, 1]),
                ir_op("mul", vec![1, 0]),
            ];
            let res = check_lowered_equivalence(&nodes, &[2, 3], false, 12, 2000);
            if !a_comm && !b_comm {
                prop_assert!(res.is_none());
            } else {
                prop_assert!(res.is_some());
            }
        }
    }
}
