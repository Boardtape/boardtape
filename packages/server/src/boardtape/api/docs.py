# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Interactive API docs (Swagger UI) at /api/docs, only with ``server.api_docs``.

The page runs a third-party script on the UI's origin, so it is opt-in, the
assets are pinned to one exact version with Subresource Integrity, and only this
route's Content-Security-Policy allows them. The OpenAPI schema itself
(/api/v1/openapi.json) is served either way.

To upgrade, change ``SWAGGER_UI_VERSION`` and both hashes together; jsDelivr
lists them at https://data.jsdelivr.com/v1/packages/npm/swagger-ui-dist@<version>?structure=flat
(``hash`` is the base64 SHA-256).
"""

from __future__ import annotations

from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from .security import content_security_policy, csp_hash
from .ui import url_prefix

DOCS_PATH = "/api/docs"
OPENAPI_PATH = "/api/v1/openapi.json"
SWAGGER_UI_VERSION = "5.36.0"
_CDN = f"https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_UI_VERSION}"
SWAGGER_JS = f"{_CDN}/swagger-ui-bundle.js"
SWAGGER_JS_SRI = "sha256-sWTFoiU15A2uCMACcWdKZ+Q37BlQmMVfzt+P+sesPIg="
SWAGGER_CSS = f"{_CDN}/swagger-ui.css"
SWAGGER_CSS_SRI = "sha256-frn1oSXkvJs/C3GGm2bRo9fFAfly9T1E75HCrmxb2l4="

#: Constant, so its CSP hash is too; the schema URL comes from a data attribute.
#: validatorUrl null: don't send the schema URL to validator.swagger.io.
INIT_SCRIPT = (
    "const el = document.getElementById('swagger-ui');"
    "SwaggerUIBundle({url: el.dataset.openapiUrl, dom_id: '#swagger-ui',"
    " deepLinking: true, validatorUrl: null, layout: 'BaseLayout',"
    " presets: [SwaggerUIBundle.presets.apis]});"
)

#: Relaxed for this page only. Swagger UI sets inline styles, and its CSS uses
#: data: images; scripts are limited to the pinned bundle and the init script.
DOCS_CSP = content_security_policy(
    script_src=f"{SWAGGER_JS} {csp_hash(INIT_SCRIPT)}",
    style_src=f"{SWAGGER_CSS} 'unsafe-inline'",
    img_src="'self' data:",
    connect_src="'self'",
)

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} API</title>
<link rel="stylesheet" href="{css}" integrity="{css_sri}" crossorigin="anonymous">
</head>
<body>
<div id="swagger-ui" data-openapi-url="{openapi_url}"></div>
<script src="{js}" integrity="{js_sri}" crossorigin="anonymous"></script>
<script>{init}</script>
</body>
</html>
"""


def mount_api_docs(app: FastAPI) -> None:
    app.get(DOCS_PATH, include_in_schema=False)(_api_docs)


async def _api_docs(request: Request) -> HTMLResponse:
    """The docs page. Not a closure over the app, for the reason ``app._openapi`` gives."""
    page = _PAGE.format(
        title=escape(request.app.title),
        css=SWAGGER_CSS,
        css_sri=SWAGGER_CSS_SRI,
        js=SWAGGER_JS,
        js_sri=SWAGGER_JS_SRI,
        openapi_url=escape(url_prefix(request.scope) + OPENAPI_PATH, quote=True),
        init=INIT_SCRIPT,
    )
    return HTMLResponse(page, headers={"Content-Security-Policy": DOCS_CSP})
