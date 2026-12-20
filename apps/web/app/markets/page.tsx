import type { Metadata } from "next";

import { MarketsView } from "@/features/markets/markets-view";

export const metadata: Metadata = { title: "P2P Markets" };

export default function Page() {
  return <MarketsView />;
}
