import type { Metadata } from "next";

import { AiView } from "@/features/ai/ai-view";

export const metadata: Metadata = { title: "AI Intelligence" };

export default function Page() {
  return <AiView />;
}
