import Link from "next/link";

import { EmptyState } from "@/components/ui/states";

export default function NotFound() {
  return (
    <div className="mx-auto max-w-xl py-12">
      <EmptyState title="Page not found">
        <p>This page does not exist.</p>
        <Link href="/" className="mt-3 inline-block text-accent underline-offset-4 hover:underline">
          Back to overview
        </Link>
      </EmptyState>
    </div>
  );
}
