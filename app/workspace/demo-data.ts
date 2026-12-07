import type { GraphViewportEdge } from '@/app/evidence-graph-viewport';
import type { FormulaNode } from './types';

export const demoNodes: FormulaNode[] = [
  {
    id: 'dot-product',
    label: 'Dot-product attention',
    formula: 'A(Q,K,V) = softmax(QKᵀ)V',
    type: 'evidence',
    x: 10,
    y: 42,
    source: 'Section 3.2 · Eq. 1',
    relation: 'baseline',
  },
  {
    id: 'scaled',
    label: 'Scaled attention',
    formula: 'softmax(QKᵀ / √dₖ)V',
    type: 'evidence',
    x: 39,
    y: 18,
    source: 'Section 3.2 · Eq. 1',
    relation: 'stabilizes',
  },
  {
    id: 'multi-head',
    label: 'Multi-head composition',
    formula: 'Concat(head₁…headₕ)Wᴼ',
    type: 'evidence',
    x: 69,
    y: 38,
    source: 'Section 3.2 · Eq. 2',
    relation: 'generalizes',
  },
  {
    id: 'kernel',
    label: 'Kernel substitution',
    formula: 'φ(Q)(φ(K)ᵀV) / Z',
    type: 'concept',
    x: 31,
    y: 68,
    source: 'Cross-paper concept',
    relation: 'approximates',
  },
  {
    id: 'mashup',
    label: 'Gated kernel heads',
    formula: 'g ⊙ Hsoftmax + (1-g) ⊙ Hkernel',
    type: 'hypothesis',
    x: 67,
    y: 76,
    source: 'Hypothesis H-004',
    relation: 'combines',
  },
];

export const demoConnections: GraphViewportEdge[] = [
  {
    id: 'demo-scaled',
    source: 'dot-product',
    target: 'scaled',
    relation: 'derived_from',
  },
  {
    id: 'demo-heads',
    source: 'scaled',
    target: 'multi-head',
    relation: 'generalizes',
  },
  {
    id: 'demo-kernel',
    source: 'dot-product',
    target: 'kernel',
    relation: 'approximates',
  },
  {
    id: 'demo-mashup-kernel',
    source: 'kernel',
    target: 'mashup',
    relation: 'derived_from',
  },
  {
    id: 'demo-mashup-heads',
    source: 'multi-head',
    target: 'mashup',
    relation: 'derived_from',
  },
];

export const demoPaperSections = [
  { label: '3.2.1 Scaled Dot-Product', count: 1, active: true },
  { label: '3.2 Multi-Head Attention', count: 4, active: false },
  { label: '3.3 Feed-Forward Networks', count: 1, active: false },
  { label: '3.5 Positional Encoding', count: 2, active: false },
  { label: '5.3 Optimizer', count: 1, active: false },
];
