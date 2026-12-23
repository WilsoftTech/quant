import type { Metadata } from "next";

import { CostProfilesView } from "@/features/cost-profiles/cost-profiles-view";

export const metadata: Metadata = { title: "Cost profiles" };

export default function Page() {
  return <CostProfilesView />;
}
