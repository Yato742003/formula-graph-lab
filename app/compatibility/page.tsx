import { buildReturnPathWithSearch, requireChatGPTUser } from '../chatgpt-auth';
import ResearchWorkspace from '../research-workspace';

export const dynamic = 'force-dynamic';

export default async function CompatibilityPage({ searchParams }: {
  searchParams?: Promise<Record<string, string | string[] | undefined>>;
}) {
  const user = await requireChatGPTUser(buildReturnPathWithSearch('/compatibility', await searchParams));
  return <ResearchWorkspace user={{ displayName: user.displayName, email: user.email }} stage="compatibility" />;
}
