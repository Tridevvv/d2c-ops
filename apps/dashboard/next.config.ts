import type { NextConfig } from "next";

const config: NextConfig = {
  devIndicators: false,
  async rewrites() {
    const api = process.env.D2C_API_URL ?? "http://127.0.0.1:8000";
    return [{ source: "/ops/:path*", destination: `${api}/:path*` }];
  },
};

export default config;
