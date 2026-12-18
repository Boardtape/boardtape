// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI reaches the API only through this module. ./schema.d.ts is generated:
// after changing a route or a model, run `pnpm --dir web generate:api` (CI's
// api-client job fails until the committed file matches the server).

export { api, createApiClient, isErrorResponse } from "./client";
export type { ApiClient, ApiClientOptions } from "./client";
export type { components, ErrorResponse, FieldError, operations, paths } from "./schema";
