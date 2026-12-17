// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Spike #19: tells the framing page that this frame loaded, which it does only
// when the response headers allowed the framing.
"use strict";
window.parent.postMessage({ type: "spike-frame", variant: document.currentScript.dataset.variant }, "*");
