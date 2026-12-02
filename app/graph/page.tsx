import { buildReturnPathWithSearch, requireChatGPTUser } from '../chatgpt-auth';
import ResearchWorkspace from '../research-workspace';

export const dynamic = 'force-dynamic';

export default async function GraphPage({
  searchParams,
}: {
  searchParams?: Promise<Record<string, string | string[] | undefined>>;
}) {
  const query = (await searchParams) ?? {};
  const user = await requireChatGPTUser(buildReturnPathWithSearch('/graph', query));
  const rawMode = query.mode;
  const mode = Array.isArray(rawMode) ? rawMode[0] : rawMode;
  return (
    <ResearchWorkspace
      user={{ displayName: user.displayName, email: user.email }}
      stage="graph"
      initialMode={mode === 'quick' || mode === 'campaign' ? mode : undefined}
    />
  );
}
