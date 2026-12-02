import { buildReturnPathWithSearch, requireChatGPTUser } from '../chatgpt-auth';
import ResearchStagePage from '../research-stage-page';

export const dynamic = 'force-dynamic';

export default async function ReportsPage({ searchParams }: {
  searchParams?: Promise<Record<string, string | string[] | undefined>>;
}) {
  const user = await requireChatGPTUser(buildReturnPathWithSearch('/reports', await searchParams));
  return <ResearchStagePage user={{ displayName: user.displayName, email: user.email }} surface="reports" />;
}
