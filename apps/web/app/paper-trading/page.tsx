import type { Metadata } from "next";

import { PaperTradingView } from "@/features/paper-trading/paper-trading-view";

export const metadata: Metadata = { title: "Paper trading" };

export default function Page() {
  return <PaperTradingView />;
}
