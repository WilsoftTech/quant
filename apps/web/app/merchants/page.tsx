import type { Metadata } from "next";

import { MerchantsView } from "@/features/merchants/merchants-view";

export const metadata: Metadata = { title: "Merchants" };

export default function Page() {
  return <MerchantsView />;
}
