import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "Analytics (planned)" };

export default function Page() {
  return <PlannedFeature href="/analytics" />;
}
