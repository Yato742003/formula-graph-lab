import { buildReturnPathWithSearch, requireChatGPTUser } from '../chatgpt-auth';
import { OpsDashboard } from '@/components/ops-dashboard';
import { WorkspaceShell } from '@/components/workspace-shell';

export const dynamic = 'force-dynamic';

export default async function OpsPage({ searchParams }: {
  searchParams?: Promise<Record<string, string | string[] | undefined>>;
}) {
  const user = await requireChatGPTUser(buildReturnPathWithSearch('/ops', await searchParams));
  return (
    <WorkspaceShell user={{ displayName: user.displayName }}>
      <OpsDashboard />
    </WorkspaceShell>
  );
}
