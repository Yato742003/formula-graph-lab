import { buildReturnPathWithSearch, requireChatGPTUser } from '../chatgpt-auth';
import { HelpCenter } from '@/components/research-help';
import { WorkspaceShell } from '@/components/workspace-shell';

export const dynamic = 'force-dynamic';

export default async function HelpPage({ searchParams }: {
  searchParams?: Promise<Record<string, string | string[] | undefined>>;
}) {
  const user = await requireChatGPTUser(buildReturnPathWithSearch('/help', await searchParams));
  return (
    <WorkspaceShell user={{ displayName: user.displayName }}>
      <HelpCenter />
    </WorkspaceShell>
  );
}
