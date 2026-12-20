// Paste through the clipboard without losing what the person had there.
const { randomUUID } = require("node:crypto");
const { setTimeout: delay } = require("node:timers/promises");

const raw = (name) => `electron application/osclipboard;format="${name}"`;
const MARK = raw("application/x-opensky-paste");
const SECRET = raw("x-kde-passwordManagerHint");
// The desktop adds these to every copy. They aren't part of the contents.
const bookkeeping = new Set(
  ["TARGETS", "TIMESTAMP", "MULTIPLE", "SAVE_TARGETS"].map(raw),
);
const LIMIT = 1000;

// When the app that owns the clipboard hangs, Electron doesn't report an error.
// It waits for seconds and returns nothing, which looks like an empty clipboard.
async function prompt(read, limit) {
  const started = performance.now();
  const late = new AbortController();
  try {
    const value = await Promise.race([
      read(),
      delay(limit, null, { signal: late.signal }).then(() => {
        throw Error("Clipboard timed out");
      }),
    ]);
    if (performance.now() - started > limit) throw Error("Clipboard timed out");
    return value;
  } finally {
    late.abort();
  }
}

// Returns one record per clipboard item, or [] only if nothing was copied.
// Throws if any part can't be read, because then it can't be put back.
async function save(place, limit = LIMIT) {
  const records = [];
  for (const item of await prompt(() => place.read(), limit)) {
    const types = item.types.filter((type) => !bookkeeping.has(type));
    if (!types.length) {
      if (item.types.length) throw Error("Clipboard contents are unreadable");
      continue;
    }
    const record = {};
    let size = 0;
    for (const type of types) {
      record[type] = await prompt(() => item.getType(type), limit);
      size += record[type].size ?? 1;
    }
    if (!size) throw Error("Clipboard contents are unreadable");
    records.push(record);
  }
  return records;
}

// A newer copy, even of the same text, doesn't carry our mark.
async function owns(place, token) {
  // Our own contents read back at once. A slow answer comes from another app.
  const items = await prompt(() => place.read(), LIMIT);
  for (const item of items)
    if (item.types.includes(MARK))
      return (await (await item.getType(MARK)).text()) === token;
  return false;
}

async function paste(
  text,
  { places, ClipboardItem, beforeSend, send, signal, limit, secret = false },
) {
  let saved;
  signal?.throwIfAborted();
  try {
    saved = [];
    for (const place of places) {
      saved.push(await save(place, limit));
      signal?.throwIfAborted();
    }
  } catch {
    signal?.throwIfAborted();
    throw Error(
      "Couldn’t save your clipboard, so nothing was pasted. Copy something else and try again.",
    );
  }
  const token = randomUUID();
  let restored = true;
  try {
    for (const place of places) {
      signal?.throwIfAborted();
      const item = {
        "text/plain": text,
        [MARK]: new Blob([token]),
      };
      // Tell KDE Klipper not to keep Opensky's temporary paste in history.
      if (secret) item[SECRET] = new Blob(["secret"]);
      await place.write([new ClipboardItem(item)]);
    }
    signal?.throwIfAborted();
    await beforeSend?.();
    signal?.throwIfAborted();
    // Shift+Insert can use either selection. A new copy invalidates the
    // proposed paste even when its text happens to match.
    // Before sending, an unreadable clipboard must also cancel the paste.
    const held = await Promise.all(
      places.map((place) => owns(place, token).catch(() => false)),
    );
    signal?.throwIfAborted();
    if (!held.every(Boolean))
      throw Error("Clipboard changed. Nothing was pasted.");
    await send();
  } finally {
    for (const [i, place] of places.entries())
      try {
        if (!(await owns(place, token))) continue;
        if (saved[i].length)
          await place.write(
            saved[i].map((record) => new ClipboardItem(record)),
          );
        else place.clear();
      } catch {
        restored = false;
      }
  }
  if (!restored) throw Error("Couldn’t put your clipboard back.");
}
module.exports = { paste, MARK, SECRET };
