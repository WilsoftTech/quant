import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "AI Intelligence (planned)" };

export default function Page() {
  return <PlannedFeature href="/ai" />;
}
