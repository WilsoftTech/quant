import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "Portfolio (planned)" };

export default function Page() {
  return <PlannedFeature href="/portfolio" />;
}
