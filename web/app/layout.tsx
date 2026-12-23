import type { Metadata, Viewport } from "next";
import { Baloo_2, Hind } from "next/font/google";
import "./globals.css";

// Both were drawn for Devanagari and Latin together, so Hindi replies look at home.
const body = Hind({ subsets: ["latin", "devanagari"], weight: ["400", "500", "600"], variable: "--body" });
const display = Baloo_2({ subsets: ["latin", "devanagari"], weight: ["600", "700"], variable: "--display" });

export const metadata: Metadata = {
  title: "Twiggy Genie",
  description: "Order food by chatting. Genie respects your diet and allergies, and asks before ordering.",
};
export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#17402f",
  interactiveWidget: "resizes-content" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return <html lang="en" className={`${body.variable} ${display.variable}`}><body>{children}</body></html>;
}
