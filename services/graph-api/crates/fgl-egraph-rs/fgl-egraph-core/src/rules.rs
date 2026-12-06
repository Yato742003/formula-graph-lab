use std::borrow::Cow;
use std::collections::BTreeSet;
use std::mem::discriminant;
use std::sync::OnceLock;

use egg::{
    rewrite, Applier, EGraph, Id, PatternAst, Rewrite, SearchMatches, Searcher, Subst, Symbol, Var,
};
use num_bigint::BigInt;
use num_rational::BigRational;
use num_traits::{One, Pow, ToPrimitive, Zero};

use crate::lang::{MathAnalysis, MathExpr};

const MAX_CONST_BITS: u64 = 128;

fn var(name: &str) -> Var {
    name.parse().expect("valid pattern var")
}

fn is_comm_true(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| eg[subst[v]].data.is_commutative == Some(true)
}

fn is_both_comm_true(
    a: &'static str,
    b: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let va = var(a);
    let vb = var(b);
    move |eg, _, subst| {
        eg[subst[va]].data.is_commutative == Some(true)
            && eg[subst[vb]].data.is_commutative == Some(true)
    }
}

fn is_scalar_noncomm_pair(
    a: &'static str,
    b: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let va = var(a);
    let vb = var(b);
    move |eg, _, subst| {
        let ca = eg[subst[va]].data.is_commutative;
        let cb = eg[subst[vb]].data.is_commutative;
        (ca == Some(true) && cb == Some(false)) || (ca == Some(false) && cb == Some(true))
    }
}

fn is_nz_comm(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| {
        let d = &eg[subst[v]].data;
        d.is_nonzero && d.is_commutative == Some(true)
    }
}

fn is_nz(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| eg[subst[v]].data.is_nonzero
}

fn is_pos(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| eg[subst[v]].data.is_positive
}

fn is_both_pos(
    a: &'static str,
    b: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let va = var(a);
    let vb = var(b);
    move |eg, _, subst| eg[subst[va]].data.is_positive && eg[subst[vb]].data.is_positive
}

fn is_nonneg(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| eg[subst[v]].data.is_nonnegative
}

fn is_real(v: &'static str) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    move |eg, _, subst| eg[subst[v]].data.is_real
}

fn is_const_neg_one(
    v: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let v = var(v);
    let neg_one = BigRational::from_integer(BigInt::from(-1));
    move |eg, _, subst| eg[subst[v]].data.constant.as_ref() == Some(&neg_one)
}

fn is_distinct(
    a: &'static str,
    b: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let va = var(a);
    let vb = var(b);
    move |eg, _, subst| eg.find(subst[va]) != eg.find(subst[vb])
}

fn is_pull_r_comm_guard(
    a: &'static str,
    num: &'static str,
) -> impl Fn(&mut EGraph<MathExpr, MathAnalysis>, Id, &Subst) -> bool {
    let va = var(a);
    let vnum = var(num);
    move |eg, _, subst| {
        eg[subst[va]].data.is_commutative == Some(true)
            || eg[subst[vnum]].data.is_commutative == Some(false)
    }
}

#[derive(Debug, Clone)]
struct AddNegSelfApplier {
    a: Var,
}

impl Applier<MathExpr, MathAnalysis> for AddNegSelfApplier {
    fn apply_one(
        &self,
        egraph: &mut EGraph<MathExpr, MathAnalysis>,
        eclass: Id,
        subst: &Subst,
        _searcher_ast: Option<&PatternAst<MathExpr>>,
        _rule_name: Symbol,
    ) -> Vec<Id> {
        let a_id = subst[self.a];
        let rhs = if egraph[a_id].data.is_commutative == Some(true) {
            egraph.add(MathExpr::Num(BigRational::zero()))
        } else {
            egraph.add(MathExpr::ZeroElem)
        };
        if egraph.union(eclass, rhs) {
            vec![eclass]
        } else {
            vec![]
        }
    }

    fn vars(&self) -> Vec<Var> {
        vec![self.a]
    }
}

#[derive(Debug, Clone)]
struct MulZeroApplier {
    other: Var,
}

impl Applier<MathExpr, MathAnalysis> for MulZeroApplier {
    fn apply_one(
        &self,
        egraph: &mut EGraph<MathExpr, MathAnalysis>,
        eclass: Id,
        subst: &Subst,
        _searcher_ast: Option<&PatternAst<MathExpr>>,
        _rule_name: Symbol,
    ) -> Vec<Id> {
        let rhs = if egraph[subst[self.other]].data.is_commutative == Some(true) {
            egraph.add(MathExpr::Num(BigRational::zero()))
        } else {
            egraph.add(MathExpr::ZeroElem)
        };
        if egraph.union(eclass, rhs) {
            vec![eclass]
        } else {
            vec![]
        }
    }

    fn vars(&self) -> Vec<Var> {
        vec![self.other]
    }
}

fn eval_const_node(egraph: &EGraph<MathExpr, MathAnalysis>, node: &MathExpr) -> Option<BigRational> {
    let val = match node {
        MathExpr::Neg([x]) => {
            let c0 = egraph[*x].data.constant.as_ref()?;
            -c0
        }
        MathExpr::Add([x, y]) => {
            let c0 = egraph[*x].data.constant.as_ref()?;
            let c1 = egraph[*y].data.constant.as_ref()?;
            c0 + c1
        }
        MathExpr::Mul([x, y]) => {
            let c0 = egraph[*x].data.constant.as_ref()?;
            let c1 = egraph[*y].data.constant.as_ref()?;
            c0 * c1
        }
        MathExpr::Div([x, y]) => {
            let c0 = egraph[*x].data.constant.as_ref()?;
            let c1 = egraph[*y].data.constant.as_ref()?;
            if c1.is_zero() {
                return None;
            }
            c0 / c1
        }
        MathExpr::Pow([x, y]) => {
            let c0 = egraph[*x].data.constant.as_ref()?;
            let c1 = egraph[*y].data.constant.as_ref()?;
            if !c1.is_integer() {
                return None;
            }
            let exp = c1.numer().to_i32()?;
            if exp.abs() > 12 {
                return None;
            }
            if c0.is_zero() && exp <= 0 {
                return None;
            }
            if exp == 0 {
                BigRational::one()
            } else {
                // Guard against oversized BigInt exponents before allocating pow result.
                if c0.numer().bits().max(c0.denom().bits()) > 4096 {
                    return None;
                }
                Pow::pow(c0, exp)
            }
        }
        _ => return None,
    };
    if val.numer().bits() <= MAX_CONST_BITS && val.denom().bits() <= MAX_CONST_BITS {
        Some(val)
    } else {
        None
    }
}

#[derive(Debug, Clone, Copy)]
struct ConstFoldRule;

impl Searcher<MathExpr, MathAnalysis> for ConstFoldRule {
    fn search_with_limit(
        &self,
        egraph: &EGraph<MathExpr, MathAnalysis>,
        limit: usize,
    ) -> Vec<SearchMatches<'_, MathExpr>> {
        if limit == 0 {
            return vec![];
        }
        let op_keys = [
            discriminant(&MathExpr::Neg([Id::from(0)])),
            discriminant(&MathExpr::Add([Id::from(0), Id::from(0)])),
            discriminant(&MathExpr::Mul([Id::from(0), Id::from(0)])),
            discriminant(&MathExpr::Div([Id::from(0), Id::from(0)])),
            discriminant(&MathExpr::Pow([Id::from(0), Id::from(0)])),
        ];
        let mut candidate_classes = BTreeSet::new();
        for key in &op_keys {
            if let Some(ids) = egraph.classes_for_op(key) {
                for id in ids {
                    candidate_classes.insert(egraph.find(id));
                }
            }
        }

        let mut out = Vec::new();
        for eclass in candidate_classes {
            if out.len() >= limit {
                break;
            }
            let cls = &egraph[eclass];
            let has_foldable = cls.nodes.iter().any(|n| {
                eval_const_node(egraph, n).is_some_and(|val| {
                    !cls.nodes
                        .iter()
                        .any(|existing| matches!(existing, MathExpr::Num(c) if c == &val))
                })
            });
            if has_foldable {
                out.push(SearchMatches {
                    eclass,
                    substs: vec![Subst::default()],
                    ast: None::<Cow<'_, PatternAst<MathExpr>>>,
                });
            }
        }
        out
    }

    fn search_eclass_with_limit(
        &self,
        egraph: &EGraph<MathExpr, MathAnalysis>,
        eclass: Id,
        limit: usize,
    ) -> Option<SearchMatches<'_, MathExpr>> {
        if limit == 0 {
            return None;
        }
        let cls = &egraph[eclass];
        let has_foldable = cls.nodes.iter().any(|n| {
            eval_const_node(egraph, n).is_some_and(|val| {
                !cls.nodes
                    .iter()
                    .any(|existing| matches!(existing, MathExpr::Num(c) if c == &val))
            })
        });
        if has_foldable {
            Some(SearchMatches {
                eclass,
                substs: vec![Subst::default()],
                ast: None,
            })
        } else {
            None
        }
    }

    fn vars(&self) -> Vec<Var> {
        vec![]
    }
}

impl Applier<MathExpr, MathAnalysis> for ConstFoldRule {
    fn apply_one(
        &self,
        egraph: &mut EGraph<MathExpr, MathAnalysis>,
        eclass: Id,
        _subst: &Subst,
        _searcher_ast: Option<&PatternAst<MathExpr>>,
        _rule_name: Symbol,
    ) -> Vec<Id> {
        let vals: Vec<BigRational> = egraph[eclass]
            .nodes
            .iter()
            .filter_map(|n| eval_const_node(egraph, n))
            .collect();
        let mut changed = Vec::new();
        for val in vals {
            let num_id = egraph.add(MathExpr::Num(val));
            if egraph.union(eclass, num_id) {
                changed.push(eclass);
            }
        }
        changed
    }
}

pub fn cached_rules() -> &'static [Rewrite<MathExpr, MathAnalysis>] {
    static RULES: OnceLock<Vec<Rewrite<MathExpr, MathAnalysis>>> = OnceLock::new();
    RULES.get_or_init(build_rules)
}

pub fn build_rules() -> Vec<Rewrite<MathExpr, MathAnalysis>> {
    vec![
        Rewrite::new("const_fold", ConstFoldRule, ConstFoldRule).expect("const_fold"),
        // Negation rules
        rewrite!("neg_zero"; "(neg 0)" => "0"),
        rewrite!("neg_zero_elem"; "(neg zero_elem)" => "zero_elem"),
        rewrite!("neg_neg"; "(neg (neg ?x))" => "?x"),
        rewrite!("neg_add"; "(neg (add ?a ?b))" => "(add (neg ?a) (neg ?b))"),
        rewrite!("neg_mul_l"; "(neg (mul ?a ?b))" => "(mul (neg ?a) ?b)"),
        rewrite!("neg_div"; "(neg (div ?a ?b))" => "(div (neg ?a) ?b)"),
        // Addition rules
        rewrite!("add_comm"; "(add ?a ?b)" => "(add ?b ?a)"),
        rewrite!("add_zero_r"; "(add ?a 0)" => "?a"),
        rewrite!("add_zero_l"; "(add 0 ?b)" => "?b"),
        rewrite!("add_zero_elem_r"; "(add ?a zero_elem)" => "?a"),
        rewrite!("add_zero_elem_l"; "(add zero_elem ?b)" => "?b"),
        rewrite!("add_double"; "(add ?a ?a)" => "(mul 2 ?a)"),
        rewrite!("add_neg_self"; "(add ?a (neg ?a))" => { AddNegSelfApplier { a: var("?a") } }),
        rewrite!("add_assoc_rl"; "(add ?a (add ?b ?c))" => "(add (add ?a ?b) ?c)"),
        rewrite!("add_assoc_lr"; "(add (add ?a ?b) ?c)" => "(add ?a (add ?b ?c))"),
        rewrite!(
            "log_mul_combine";
            "(add (log ?x) (log ?y))" => "(log (mul ?x ?y))"
            if is_both_pos("?x", "?y")
        ),
        rewrite!(
            "log_div_combine";
            "(add (log ?x) (neg (log ?y)))" => "(log (div ?x ?y))"
            if is_both_pos("?x", "?y")
        ),
        // Multiplication rules (strictly non-commutative unless guarded)
        rewrite!("mul_one_l"; "(mul 1 ?b)" => "?b"),
        rewrite!("mul_one_r"; "(mul ?a 1)" => "?a"),
        rewrite!("mul_zero_l"; "(mul 0 ?b)" => { MulZeroApplier { other: var("?b") } }),
        rewrite!("mul_zero_r"; "(mul ?a 0)" => { MulZeroApplier { other: var("?a") } }),
        rewrite!("mul_zero_elem_l"; "(mul zero_elem ?b)" => "zero_elem"),
        rewrite!("mul_zero_elem_r"; "(mul ?a zero_elem)" => "zero_elem"),
        rewrite!(
            "mul_comm_scalar";
            "(mul ?a ?b)" => "(mul ?b ?a)"
            if is_both_comm_true("?a", "?b")
        ),
        rewrite!(
            "mul_scalar_comm";
            "(mul ?a ?b)" => "(mul ?b ?a)"
            if is_scalar_noncomm_pair("?a", "?b")
        ),
        rewrite!("mul_neg_l"; "(mul (neg ?x) ?b)" => "(neg (mul ?x ?b))"),
        rewrite!("distrib_r"; "(mul (add ?x ?y) ?b)" => "(add (mul ?x ?b) (mul ?y ?b))"),
        rewrite!("mul_assoc_lr"; "(mul (mul ?x ?y) ?b)" => "(mul ?x (mul ?y ?b))"),
        rewrite!(
            "div_mul_cancel_l";
            "(mul (div ?num ?den) ?den)" => "?num"
            if is_nz_comm("?den")
        ),
        rewrite!(
            "div_mul_pull_l";
            "(mul (div ?num ?den) ?b)" => "(div (mul ?num ?b) ?den)"
            if is_nz_comm("?den")
            if is_distinct("?den", "?b")
        ),
        rewrite!("mul_neg_r"; "(mul ?a (neg ?y))" => "(neg (mul ?a ?y))"),
        rewrite!("distrib_l"; "(mul ?a (add ?x ?y))" => "(add (mul ?a ?x) (mul ?a ?y))"),
        rewrite!("mul_assoc_rl"; "(mul ?a (mul ?x ?y))" => "(mul (mul ?a ?x) ?y)"),
        rewrite!(
            "div_mul_cancel_r";
            "(mul ?den (div ?num ?den))" => "?num"
            if is_nz_comm("?den")
        ),
        rewrite!(
            "div_mul_pull_r";
            "(mul ?a (div ?num ?den))" => "(div (mul ?a ?num) ?den)"
            if is_nz_comm("?den")
            if is_distinct("?den", "?a")
            if is_pull_r_comm_guard("?a", "?num")
        ),
        // Division rules
        rewrite!("div_one"; "(div ?num 1)" => "?num"),
        rewrite!(
            "div_self";
            "(div ?x ?x)" => "1"
            if is_nz("?x")
        ),
        rewrite!(
            "div_to_pow";
            "(div ?num ?den)" => "(mul ?num (pow ?den -1))"
            if is_nz_comm("?den")
        ),
        rewrite!(
            "div_add_distrib";
            "(div (add ?x ?y) ?den)" => "(add (div ?x ?den) (div ?y ?den))"
            if is_nz_comm("?den")
        ),
        rewrite!(
            "div_neg_num";
            "(div (neg ?x) ?den)" => "(neg (div ?x ?den))"
            if is_nz_comm("?den")
        ),
        // Power rules
        rewrite!("pow_one"; "(pow ?base 1)" => "?base"),
        rewrite!("pow_two"; "(pow ?base 2)" => "(mul ?base ?base)"),
        rewrite!(
            "pow_neg_one_div";
            "(pow ?base ?exp)" => "(div 1 ?base)"
            if is_const_neg_one("?exp")
            if is_nz_comm("?base")
        ),
        // Non-commutative matrix transpose rules
        rewrite!(
            "transpose_scalar";
            "(transpose ?x)" => "?x"
            if is_comm_true("?x")
        ),
        rewrite!("transpose_involutive"; "(transpose (transpose ?x))" => "?x"),
        rewrite!(
            "transpose_mul";
            "(transpose (mul ?a ?b))" => "(mul (transpose ?b) (transpose ?a))"
        ),
        rewrite!(
            "transpose_add";
            "(transpose (add ?a ?b))" => "(add (transpose ?a) (transpose ?b))"
        ),
        rewrite!(
            "transpose_neg";
            "(transpose (neg ?x))" => "(neg (transpose ?x))"
        ),
        // Guarded logarithm, exponential, and square-root rules
        rewrite!(
            "log_exp";
            "(log (exp ?x))" => "?x"
            if is_real("?x")
        ),
        rewrite!(
            "log_div_expand";
            "(log (div ?num ?den))" => "(add (log ?num) (neg (log ?den)))"
            if is_both_pos("?num", "?den")
        ),
        rewrite!(
            "log_mul_expand";
            "(log (mul ?a ?b))" => "(add (log ?a) (log ?b))"
            if is_both_pos("?a", "?b")
        ),
        rewrite!(
            "exp_log";
            "(exp (log ?x))" => "?x"
            if is_pos("?x")
        ),
        rewrite!(
            "sqrt_sq";
            "(sqrt (pow ?x 2))" => "?x"
            if is_nonneg("?x")
        ),
        rewrite!(
            "sqrt_mul_self";
            "(sqrt (mul ?x ?x))" => "?x"
            if is_nonneg("?x")
        ),
    ]
}
