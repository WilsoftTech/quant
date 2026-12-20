import type { Metadata } from "next";

import { PlannedFeature } from "@/features/planned/planned-feature";

export const metadata: Metadata = { title: "Transactions (planned)" };

export default function Page() {
  return <PlannedFeature href="/transactions" />;
}
