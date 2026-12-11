// Auth.js's sign-in, callback and sign-out endpoints (/api/auth/*), as its Next.js guide sets them up.
// The Entra app registration's redirect URI points here: <site>/api/auth/callback/microsoft-entra-id

import { handlers } from "../../../../auth";

export const { GET, POST } = handlers;
