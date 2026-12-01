import "./globals.css";
import type { ReactNode } from "react";

export const metadata = { title: "Bot Desk — paper", description: "Plain-English strategies, paper-traded on NSE/BSE" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
