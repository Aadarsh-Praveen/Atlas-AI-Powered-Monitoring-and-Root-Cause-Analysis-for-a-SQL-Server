// Next.js configuration for the Atlas dashboard.
//
// One safety check runs here, because this file is read by `next build` and `next start`
// (both with NODE_ENV=production) before anything is served: the development sign-in
// bypass must never reach a build. lib/config.js checks it again at runtime.

if (process.env.ATLAS_DEV_AUTH_BYPASS === "true" && process.env.NODE_ENV !== "development") {
  throw new Error(
    "ATLAS_DEV_AUTH_BYPASS=true is for `npm run dev` only. Remove it: a build or `next start` " +
      "with the sign-in bypass on would let anyone in.",
  );
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Development only: React renders twice to surface side-effect bugs early.
  reactStrictMode: true,
  // Don't advertise the framework.
  poweredByHeader: false,
};

export default nextConfig;
