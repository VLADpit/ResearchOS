/**
 * Generate the source app icon (1024x1024 PNG) without any image library.
 *
 * Writes a solid accent-blue square with a simple "R"-free flat design; the
 * Tauri CLI (`npx tauri icon`) derives all required formats (png sizes and
 * .ico) from this source image. Run from the `frontend/` directory:
 *
 *   node scripts/generate-app-icon.mjs
 *   npx tauri icon app-icon-src.png
 */
import { deflateSync } from 'node:zlib';
import { writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const SIZE = 1024;
// ResearchOS accent color (#2456a6) with a slightly lighter inner field.
const BORDER = [36, 86, 166];
const FIELD = [247, 248, 250];
const CORNER_RADIUS = 180;

const crcTable = new Int32Array(256).map((_, index) => {
  let value = index;
  for (let bit = 0; bit < 8; bit += 1) {
    value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  }
  return value;
});

function crc32(buffer) {
  let crc = -1;
  for (const byte of buffer) {
    crc = crcTable[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ -1) >>> 0;
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const typeBuffer = Buffer.from(type, 'ascii');
  const crcBuffer = Buffer.alloc(4);
  crcBuffer.writeUInt32BE(crc32(Buffer.concat([typeBuffer, data])), 0);
  return Buffer.concat([length, typeBuffer, data, crcBuffer]);
}

function inRoundedSquare(x, y) {
  const r = CORNER_RADIUS;
  // Corner circle centers.
  const cx = x < r ? r : x >= SIZE - r ? SIZE - r - 1 : x;
  const cy = y < r ? r : y >= SIZE - r ? SIZE - r - 1 : y;
  const dx = x - cx;
  const dy = y - cy;
  const outsideCorner = (x < r || x >= SIZE - r) && (y < r || y >= SIZE - r);
  return !outsideCorner || dx * dx + dy * dy <= r * r;
}

function buildPng() {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(SIZE, 0);
  ihdr.writeUInt32BE(SIZE, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // color type: RGBA
  // 10-13: compression/filter/interlace = 0.

  const raw = Buffer.alloc(SIZE * (SIZE * 4 + 1));
  for (let y = 0; y < SIZE; y += 1) {
    const rowStart = y * (SIZE * 4 + 1);
    raw[rowStart] = 0; // filter: none
    for (let x = 0; x < SIZE; x += 1) {
      const offset = rowStart + 1 + x * 4;
      if (!inRoundedSquare(x, y)) {
        raw[offset + 3] = 0; // transparent outside the rounded square
        continue;
      }
      const edge = Math.min(x, y, SIZE - 1 - x, SIZE - 1 - y);
      const color = edge < 48 ? BORDER : FIELD;
      raw[offset] = color[0];
      raw[offset + 1] = color[1];
      raw[offset + 2] = color[2];
      raw[offset + 3] = 255;
    }
  }

  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

const outputDir = join(dirname(fileURLToPath(import.meta.url)), '..');
writeFileSync(join(outputDir, 'app-icon-src.png'), buildPng());
console.log('Wrote app-icon-src.png (1024x1024).');