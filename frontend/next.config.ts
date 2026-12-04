import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // Plain static files in out/, served by the FastAPI app (and the Docker image).
  output: "export",
  trailingSlash: true,
};

export default nextConfig;
