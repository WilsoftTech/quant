import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "Opportunities (planned)" };

export default function Page() {
  return <PlannedFeature href="/opportunities" />;
}
