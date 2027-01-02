// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// Passes what the player decodes to the page, with the audio clock's frame.
registerProcessor("tap", class extends AudioWorkletProcessor {
  constructor() { super(); this.on = false; this.port.onmessage = (e) => { this.on = e.data; }; }
  process([input]) {
    if (this.on && input[0]) this.port.postMessage({ frame: currentFrame, data: input[0].slice() });
    return true;
  }
});
