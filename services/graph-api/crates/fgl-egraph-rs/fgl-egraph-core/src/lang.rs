use egg::{define_language, Analysis, DidMerge, EGraph, Id, Symbol};
use num_rational::BigRational;
use num_traits::{Signed, Zero};

pub type SeedFlags = (Option<bool>, bool, bool, bool, bool);

define_language! {
    pub enum MathExpr {
        "zero_elem" = ZeroElem,
        "const:pi" = ConstPi,
        "neg" = Neg([Id; 1]),
        "add" = Add([Id; 2]),
        "mul" = Mul([Id; 2]),
        "div" = Div([Id; 2]),
        "pow" = Pow([Id; 2]),
        "transpose" = Transpose([Id; 1]),
        "exp" = Exp([Id; 1]),
        "sqrt" = Sqrt([Id; 1]),
        "log" = Log([Id; 1]),
        Num(BigRational),
        Sym(Symbol),
        Call(Symbol, Box<[Id]>),
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct EClassData {
    pub is_commutative: Option<bool>,
    pub is_nonzero: bool,
    pub is_positive: bool,
    pub is_nonnegative: bool,
    pub is_real: bool,
    pub constant: Option<BigRational>,
}

impl EClassData {
    pub fn from_seed(seed: SeedFlags) -> Self {
        Self {
            is_commutative: seed.0,
            is_nonzero: seed.1,
            is_positive: seed.2,
            is_nonnegative: seed.3,
            is_real: seed.4,
            constant: None,
        }
    }
}

pub fn join_commutativity(left: Option<bool>, right: Option<bool>) -> Option<bool> {
    match (left, right) {
        (Some(false), _) | (_, Some(false)) => Some(false),
        (Some(true), _) | (_, Some(true)) => Some(true),
        (None, None) => None,
    }
}

pub fn merge_data(left: &EClassData, right: &EClassData) -> EClassData {
    let mut is_pos = left.is_positive || right.is_positive;
    let mut is_nonneg = left.is_nonnegative || right.is_nonnegative || is_pos;
    let mut is_nz = left.is_nonzero || right.is_nonzero || is_pos;
    let mut is_real = left.is_real || right.is_real || is_pos || is_nonneg;
    let const_val = left.constant.clone().or_else(|| right.constant.clone());
    if let Some(ref c) = const_val {
        is_nz = is_nz || !c.is_zero();
        is_pos = is_pos || c.is_positive();
        is_nonneg = is_nonneg || !c.is_negative();
        is_real = true;
    }
    EClassData {
        is_commutative: join_commutativity(left.is_commutative, right.is_commutative),
        is_nonzero: is_nz,
        is_positive: is_pos,
        is_nonnegative: is_nonneg,
        is_real,
        constant: const_val,
    }
}

#[derive(Default, Clone, Copy)]
pub struct MathAnalysis;

impl Analysis<MathExpr> for MathAnalysis {
    type Data = EClassData;

    fn make(egraph: &mut EGraph<MathExpr, Self>, enode: &MathExpr, _id: Id) -> Self::Data {
        let data = |id: Id| &egraph[id].data;
        match enode {
            MathExpr::Num(val) => EClassData {
                is_commutative: Some(true),
                is_nonzero: !val.is_zero(),
                is_positive: val.is_positive(),
                is_nonnegative: !val.is_negative(),
                is_real: true,
                constant: Some(val.clone()),
            },
            MathExpr::ConstPi => EClassData {
                is_commutative: Some(true),
                is_nonzero: true,
                is_positive: true,
                is_nonnegative: true,
                is_real: true,
                constant: None,
            },
            MathExpr::ZeroElem => EClassData {
                is_commutative: None,
                is_nonzero: false,
                is_positive: false,
                is_nonnegative: true,
                is_real: true,
                constant: None,
            },
            MathExpr::Neg([x]) => {
                let c = data(*x);
                EClassData {
                    is_commutative: c.is_commutative,
                    is_nonzero: c.is_nonzero,
                    is_positive: false,
                    is_nonnegative: false,
                    is_real: c.is_real,
                    constant: c.constant.as_ref().map(|v| -v),
                }
            }
            MathExpr::Add([l, r]) => {
                let (ld, rd) = (data(*l), data(*r));
                let is_pos =
                    (ld.is_positive && rd.is_nonnegative) || (ld.is_nonnegative && rd.is_positive);
                let is_nonneg = ld.is_nonnegative && rd.is_nonnegative;
                let is_nz = is_pos
                    || (ld.constant.as_ref().is_some_and(Zero::is_zero) && rd.is_nonzero)
                    || (rd.constant.as_ref().is_some_and(Zero::is_zero) && ld.is_nonzero);
                EClassData {
                    is_commutative: join_commutativity(ld.is_commutative, rd.is_commutative),
                    is_nonzero: is_nz,
                    is_positive: is_pos,
                    is_nonnegative: is_nonneg,
                    is_real: ld.is_real && rd.is_real,
                    constant: None,
                }
            }
            MathExpr::Mul([l, r]) => {
                let (ld, rd) = (data(*l), data(*r));
                let is_pos = ld.is_positive && rd.is_positive;
                let is_nonneg = is_pos || (ld.is_nonnegative && rd.is_nonnegative);
                let is_nz = ld.is_nonzero && rd.is_nonzero;
                let comm = if ld.is_commutative == Some(false) || rd.is_commutative == Some(false) {
                    Some(false)
                } else if ld.is_commutative == Some(true) && rd.is_commutative == Some(true) {
                    Some(true)
                } else {
                    None
                };
                EClassData {
                    is_commutative: comm,
                    is_nonzero: is_nz,
                    is_positive: is_pos,
                    is_nonnegative: is_nonneg,
                    is_real: ld.is_real && rd.is_real,
                    constant: None,
                }
            }
            MathExpr::Div([l, r]) => {
                let (ld, rd) = (data(*l), data(*r));
                let is_pos = ld.is_positive && rd.is_positive;
                let is_nonneg = ld.is_nonnegative && rd.is_positive;
                let is_nz = ld.is_nonzero && rd.is_nonzero;
                let comm = if rd.is_commutative == Some(true) {
                    ld.is_commutative
                } else {
                    None
                };
                EClassData {
                    is_commutative: comm,
                    is_nonzero: is_nz,
                    is_positive: is_pos,
                    is_nonnegative: is_nonneg,
                    is_real: ld.is_real && rd.is_real && rd.is_nonzero,
                    constant: None,
                }
            }
            MathExpr::Pow([b, e]) => {
                let (bd, ed) = (data(*b), data(*e));
                let is_int_exp = ed.constant.as_ref().is_some_and(|c| c.is_integer());
                let is_even_int = ed
                    .constant
                    .as_ref()
                    .is_some_and(|c| c.is_integer() && (c.numer() % 2_i32).is_zero());
                let bad_zero_pow = bd.constant.as_ref().is_some_and(Zero::is_zero)
                    && ed.constant.as_ref().is_some_and(|c| !c.is_positive());
                let is_pos = bd.is_positive && ed.is_real;
                let is_nonneg = (bd.is_nonnegative && ed.is_real && !bad_zero_pow)
                    || (bd.is_real && is_even_int);
                EClassData {
                    is_commutative: bd.is_commutative,
                    is_nonzero: is_pos || bd.is_nonzero,
                    is_positive: is_pos,
                    is_nonnegative: is_nonneg,
                    is_real: bd.is_real && (bd.is_positive || is_int_exp),
                    constant: None,
                }
            }
            MathExpr::Transpose([x]) => EClassData {
                is_commutative: Some(false),
                is_real: data(*x).is_real,
                ..EClassData::default()
            },
            MathExpr::Exp([x]) => {
                let ad = data(*x);
                EClassData {
                    is_commutative: ad.is_commutative,
                    is_nonzero: true,
                    is_positive: ad.is_real,
                    is_nonnegative: ad.is_real,
                    is_real: ad.is_real,
                    constant: None,
                }
            }
            MathExpr::Sqrt([x]) => {
                let ad = data(*x);
                EClassData {
                    is_commutative: ad.is_commutative,
                    is_nonzero: ad.is_positive,
                    is_positive: ad.is_positive,
                    is_nonnegative: ad.is_nonnegative,
                    is_real: ad.is_nonnegative,
                    constant: None,
                }
            }
            MathExpr::Log([x]) => {
                let ad = data(*x);
                EClassData {
                    is_commutative: ad.is_commutative,
                    is_real: ad.is_positive,
                    ..EClassData::default()
                }
            }
            MathExpr::Sym(_) | MathExpr::Call(_, _) => EClassData::default(),
        }
    }

    fn merge(&mut self, to: &mut Self::Data, from: Self::Data) -> DidMerge {
        let merged = merge_data(to, &from);
        let to_changed = merged != *to;
        let from_changed = merged != from;
        *to = merged;
        DidMerge(to_changed, from_changed)
    }
}
