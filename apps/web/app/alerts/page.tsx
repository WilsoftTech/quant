import type { Metadata } from "next";

import { AlertsView } from "@/features/alerts/alerts-view";

export const metadata: Metadata = { title: "Alerts" };

export default function Page() {
  return <AlertsView />;
}
