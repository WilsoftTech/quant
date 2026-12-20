import { Badge, type Tone } from "@/components/ui/badge";
import { humanize } from "@/lib/format";
import type { CapabilityStatus } from "@/types/api";

const TONE: Record<CapabilityStatus, Tone> = {
  VERIFIED_LIVE: "positive",
  SIMULATED: "warning",
  DOCUMENTED_NOT_TESTED: "info",
  REQUIRES_AUTHENTICATION: "neutral",
  REQUIRES_MERCHANT_APPROVAL: "neutral",
  UNSUPPORTED: "negative",
  BLOCKED: "negative",
  UNKNOWN: "neutral",
};

export function CapabilityStatusBadge({ status }: { status: CapabilityStatus }) {
  return <Badge tone={TONE[status]}>{humanize(status)}</Badge>;
}
