import type { Metadata, Viewport } from "next";
import { Jost } from "next/font/google";
import "./globals.css";

/* Effra is a commercial font — licensed .woff2 files dropped into
   public/fonts/ win via the @font-face rules in globals.css; Jost (a very
   close geometric-sans match) is the always-available fallback. */
const jost = Jost({
  subsets: ["latin"],
  variable: "--font-jost",
  display: "swap",
});

export const metadata: Metadata = {
  title: "NetSync AI",
  description: "AI-driven distributed file management and synchronization",
  appleWebApp: {
    capable: true,
    title: "NetSync",
    statusBarStyle: "black-translucent",
  },
};

export const viewport: Viewport = {
  themeColor: "#111113",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <head>
        <link rel="manifest" href="/manifest.webmanifest" />
        {/* restore the user's theme before paint so there is no flash */}
        <script dangerouslySetInnerHTML={{ __html:
          `try{document.documentElement.dataset.theme=` +
          `localStorage.getItem("netsync:theme")||"dark"}catch(e){}` }} />
      </head>
      <body className={`${jost.variable} min-h-screen antialiased`}>{children}</body>
    </html>
  );
}
