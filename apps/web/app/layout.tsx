import type { Metadata, Viewport } from "next";
import { Geist, IBM_Plex_Mono, Space_Grotesk } from "next/font/google";

import { AppShell } from "@/components/shell/app-shell";
import { SystemStatusProvider } from "@/features/system/system-status";

import "./globals.css";

// Brand and major headings. Variable font: only the weight axis is loaded.
const spaceGrotesk = Space_Grotesk({
  variable: "--font-space-grotesk",
  subsets: ["latin"],
  display: "swap",
});

// General interface typography (variable font).
const geist = Geist({
  variable: "--font-geist",
  subsets: ["latin"],
  display: "swap",
});

// Prices, financial metrics and technical data. Static font: only the weights used.
const plexMono = IBM_Plex_Mono({
  variable: "--font-plex-mono",
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "Wilsoft Quant",
    template: "%s · Wilsoft Quant",
  },
  description: "Market Intelligence. Precision Trading. P2P market intelligence by Wilsoft Labs.",
  applicationName: "Wilsoft Quant",
  // Private tool: there is no authentication yet. Keep it out of search indexes.
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  themeColor: "#080C14",
  colorScheme: "dark",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`${spaceGrotesk.variable} ${geist.variable} ${plexMono.variable} antialiased`}
    >
      <body className="min-h-dvh bg-bg text-fg">
        <SystemStatusProvider>
          <AppShell>{children}</AppShell>
        </SystemStatusProvider>
      </body>
    </html>
  );
}
