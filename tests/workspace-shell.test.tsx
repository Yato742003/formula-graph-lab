// @vitest-environment jsdom

import './setup';

import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { useRouter } from 'next/navigation';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  WorkbenchLeftSpine,
  WorkspaceShell,
  withContext,
} from '../components/workspace-shell';
import StageNav from '../components/workspace-shell';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('workspace stage navigation', () => {
  it('preserves workspace context before a guide anchor and excludes unrelated parameters', () => {
    const params = new URLSearchParams('paper_id=p-1&spec_id=s-1&candidate_id=c-1&unrelated=ignored');
    expect(withContext('/graph#paper-import', params)).toBe('/graph?paper_id=p-1&spec_id=s-1&candidate_id=c-1#paper-import');
    expect(withContext('/help', params)).toBe('/help?paper_id=p-1&spec_id=s-1&candidate_id=c-1');
  });

  it('preserves explicit query keys in href and propagates valid workbench mode without double question marks', () => {
    const campaignParams = new URLSearchParams('paper_id=p-1&spec_id=s-1&mode=campaign&unrelated=ignored');
    expect(withContext('/graph?mode=quick', campaignParams)).toBe('/graph?mode=quick&paper_id=p-1&spec_id=s-1');
    expect(withContext('/graph?mode=quick#paper-import', campaignParams)).toBe(
      '/graph?mode=quick&paper_id=p-1&spec_id=s-1#paper-import',
    );
    expect(withContext('/spec', campaignParams)).toBe('/spec?paper_id=p-1&spec_id=s-1&mode=campaign');
    expect(withContext('/proposals', new URLSearchParams('paper_id=p-1&mode=invalid'))).toBe('/proposals?paper_id=p-1');
  });

  it('exposes one compact navigation surface with all five research stages', () => {
    window.history.pushState({}, '', '/proposals?paper_id=p-1&spec_id=s-1');
    render(<StageNav />);

    expect(screen.getByRole('navigation', { name: 'Research stages' })).toBeTruthy();
    expect(screen.getAllByRole('link')).toHaveLength(5);
    expect(screen.getByRole('link', { name: /Proposals/i }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('link', { name: /Reports/i }).getAttribute('href')).toBe('/reports?paper_id=p-1&spec_id=s-1');
  });

  it('renders the 3-zone SaaS workbench with unpinned tenant context, breadcrumb subbar, and ] inspector toggle', () => {
    window.history.pushState({}, '', '/proposals');
    const { container } = render(
      <WorkspaceShell
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        inspectorTitle="Proposal inspector"
        inspector={<p>Scoped inspector guarantees</p>}
      >
        <div>Stage canvas body</div>
      </WorkspaceShell>,
    );

    const shell = container.querySelector('.wb-shell');
    expect(container.querySelectorAll('main aside')).toHaveLength(0);
    expect(container.querySelectorAll('main')).toHaveLength(1);
    expect(shell).toBeTruthy();
    expect(shell?.getAttribute('data-workbench-mode')).toBe('campaign');

    const leftSpine = screen.getByRole('complementary', { name: 'Workspace navigation' });
    expect(within(leftSpine).getByText('None pinned')).toBeTruthy();
    expect(within(leftSpine).getByText('Unfrozen draft')).toBeTruthy();
    expect(within(leftSpine).getByText('Ada Lovelace')).toBeTruthy();

    expect(screen.getByText('Workspace')).toBeTruthy();
    expect(screen.getByText('04 Proposals · Compile move')).toBeTruthy();
    expect(screen.getByText('Stage canvas body')).toBeTruthy();

    const rightInspector = screen.getByRole('complementary', { name: 'Stage inspector' });
    expect(within(rightInspector).getByText('Proposal inspector')).toBeTruthy();
    expect(within(rightInspector).getByText('Scoped inspector guarantees')).toBeTruthy();
    expect(rightInspector.classList.contains('is-collapsed')).toBe(false);
    expect(shell?.classList.contains('is-right-collapsed')).toBe(false);

    fireEvent.keyDown(window, { key: ']' });
    expect(rightInspector.classList.contains('is-collapsed')).toBe(true);
    expect(shell?.classList.contains('is-right-collapsed')).toBe(true);

    fireEvent.keyDown(window, { key: ']' });
    expect(rightInspector.classList.contains('is-collapsed')).toBe(false);
    expect(shell?.classList.contains('is-right-collapsed')).toBe(false);
  });

  it('renders the 4-step quick flow without Spec context in WorkbenchLeftSpine quick mode', () => {
    window.history.pushState({}, '', '/graph');
    render(
      <WorkbenchLeftSpine
        user={{ displayName: 'Ada Lovelace' }}
        mode="quick"
        showWalkthroughToggle
      />,
    );

    const quickNav = screen.getByRole('navigation', { name: 'Quick workbench flow' });
    expect(within(quickNav).getByText('1. Import Paper')).toBeTruthy();
    expect(within(quickNav).getByText('2. Review Variables')).toBeTruthy();
    expect(within(quickNav).getByText('3. Verify Derivation')).toBeTruthy();
    expect(within(quickNav).getByText('4. Export Report')).toBeTruthy();
    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(screen.queryByText('Unfrozen draft')).toBeNull();
    expect(screen.queryByRole('button', { name: /Sample walkthrough/i })).toBeNull();
  });

  it('navigates stages via Alt+1..5 using router.push with preserved workspace context and without window.location.assign', () => {
    window.history.pushState(
      {},
      '',
      '/proposals?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign&ignored=extra',
    );
    const assignSpy = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        pathname: '/proposals',
        search: '?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign&ignored=extra',
        hash: '',
        href: 'http://localhost:3000/proposals?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign&ignored=extra',
        origin: originalLocation.origin,
        assign: assignSpy,
      } as unknown as Location,
    });

    const router = useRouter();
    const pushSpy = vi.spyOn(router, 'push');
    pushSpy.mockClear();

    try {
      render(
        <WorkspaceShell user={{ displayName: 'Ada Lovelace' }}>
          <div>Shortcut test body</div>
        </WorkspaceShell>,
      );

      const expectedPaths = [
        '/graph?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign',
        '/spec?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign',
        '/compatibility?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign',
        '/proposals?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign',
        '/reports?paper_id=p-42&spec_id=s-99&candidate_id=c-7&mode=campaign',
      ];

      for (const [idx, key] of ['1', '2', '3', '4', '5'].entries()) {
        fireEvent.keyDown(window, { key, altKey: true });
        expect(pushSpy).toHaveBeenNthCalledWith(idx + 1, expectedPaths[idx]);
      }

      // Modifier combinations with Alt or out-of-range keys should not navigate.
      fireEvent.keyDown(window, { key: '1', altKey: true, ctrlKey: true });
      fireEvent.keyDown(window, { key: '6', altKey: true });
      expect(pushSpy).toHaveBeenCalledTimes(5);
      expect(assignSpy).not.toHaveBeenCalled();
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });

  it('collapses mobile stage inspector by default and reveals/focuses #stage-inspector on expand', () => {
    window.history.pushState({}, '', '/proposals');
    const originalMatchMedia = window.matchMedia;
    const scrollIntoView = vi.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scrollIntoView });
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query.includes('max-width: 768px'),
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
    try {
      const { container } = render(
        <WorkspaceShell
          user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
          inspectorTitle="Proposal inspector"
          inspector={<p>Scoped inspector guarantees</p>}
        >
          <div>Stage canvas body</div>
        </WorkspaceShell>,
      );
      const shell = container.querySelector('.wb-shell');
      expect(shell?.getAttribute('data-inspector-override')).toBe('auto');
      expect(shell?.classList.contains('is-right-collapsed')).toBe(true);

      const toggle = screen.getByRole('button', { name: 'Expand inspector' });
      expect(toggle.getAttribute('aria-controls')).toBe('stage-inspector');
      expect(toggle.getAttribute('aria-expanded')).toBe('false');
      fireEvent.click(toggle);

      expect(shell?.getAttribute('data-inspector-override')).toBe('open');
      expect(shell?.classList.contains('is-right-collapsed')).toBe(false);
      const inspector = container.querySelector('#stage-inspector');
      expect(inspector).toBeTruthy();
      expect(document.activeElement).toBe(inspector);
      expect(scrollIntoView).toHaveBeenCalledWith({ block: 'start' });
    } finally {
      Object.defineProperty(window, 'matchMedia', { configurable: true, value: originalMatchMedia });
    }
  });
});
