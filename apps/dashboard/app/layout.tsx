import type { Metadata } from "next";
import type { ReactNode } from "react";
import "@fontsource-variable/inter";
import "@fontsource-variable/space-grotesk";
import "./style.css";

export const metadata: Metadata = {
  title: "D2C Ops | Agent City",
  description: "Monitor live AI agent workers, manage ecommerce operations and review customer support recommendations.",
  icons: { icon: "/brand/d2c-mark.png" },
};

export default function Layout({ children }: { children: ReactNode }) {
  return <html lang="en"><body>{children}</body></html>;
}
