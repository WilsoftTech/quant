import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "Merchants (planned)" };

export default function Page() {
  return <PlannedFeature href="/merchants" />;
}
