const test = require("node:test");
const assert = require("node:assert/strict");
const { language, translate, translateDocument } = require("../app/i18n");

test("Korean regional variants select Korean and unsupported UI locales fall back to English", () => {
  for (const locale of ["ko", "ko-KR", "ko_KR", "KO-kp"])
    assert.equal(language(locale), "ko");
  for (const locale of ["en", "ja-JP", "kok", undefined])
    assert.equal(language(locale), "en");
  assert.equal(translate("en", "Start listening"), "Start listening");
  assert.equal(translate("ko", "Start listening"), "듣기 시작");
  assert.equal(translate("ko", "External diagnostic"), "External diagnostic");
});

test("Chinese UI honors the script before the region and survives a second lookup", () => {
  for (const locale of [
    "zh",
    "zh-CN",
    "zh_SG",
    "zh-MY",
    "ZH-hans-TW",
    "zh-Hans-HK",
  ])
    assert.equal(language(locale), "zh-Hans");
  for (const locale of ["zh-TW", "zh_hk", "ZH-MO", "zh_Hant_CN", "zh-Hant-TW"])
    assert.equal(language(locale), "zh-Hant");
  for (const locale of ["zh-Hans", "zh-Hant"])
    assert.equal(language(language(locale)), locale);
  for (const locale of ["zhx", "en-ZH", "en-HK", "ja-TW", null])
    assert.equal(language(locale), "en");
});

test("a missing GNOME or KDE Plasma keyboard layout explains the pause in each language", () => {
  for (const desktop of ["GNOME", "KDE Plasma"]) {
    const message = `Paused · ${desktop} couldn’t confirm your keyboard layout.`;
    for (const [locale, label] of [
      ["ko", "키보드"],
      ["zh-Hans", "键盘布局"],
      ["zh-Hant", "鍵盤配置"],
    ]) {
      const translated = translate(locale, message);
      assert(translated.includes(label));
      assert(translated.includes(` · ${desktop}`));
    }
  }
  const { permissions } = require("../app/permissions");
  const plasma = permissions("linux", {}, false, {}, () => true, true, true);
  const unsupported = permissions(
    "linux",
    {},
    false,
    { WAYLAND_DISPLAY: "wayland-0" },
    () => true,
    false,
    false,
  );
  for (const locale of ["ko", "zh-Hans", "zh-Hant"]) {
    for (const text of [
      plasma.detail,
      plasma.screenDetail,
      unsupported.detail,
    ]) {
      const translated = translate(locale, text);
      assert.notEqual(translated, text, locale + ": " + text);
      assert(translated.includes("KDE Plasma"), locale + ": " + translated);
    }
  }
});

test("privacy notices name who receives what, and keep a diagnostic as it is", () => {
  const notice =
    "Your voice and screen go to {service} until you stop. This can cost money.";
  for (const [locale, privacy, allow] of [
    ["ko", /중지할 때까지 음성과 화면.*Google.*요금/, "허용"],
    ["zh-Hans", /停止之前，声音和屏幕.*Google.*费用/, "允许"],
    ["zh-Hant", /停止之前，聲音和螢幕.*Google.*費用/, "允許"],
  ]) {
    assert.match(translate(locale, notice, { service: "Google" }), privacy);
    assert.equal(translate(locale, "Allow"), allow);
    // A value is never read as another gap to fill in.
    assert.match(
      translate(locale, "{service} didn’t accept your key", {
        service: "NotAllowedError {service}",
      }),
      /NotAllowedError \{service\}/,
    );
    assert.equal(
      translate(locale, "External diagnostic"),
      "External diagnostic",
    );
  }
});

test("static localization updates text and ARIA, but not option values or scripts", () => {
  const label = { parentElement: { closest: () => null } };
  const script = { data: "Stop", parentElement: { closest: () => true } };
  const attrs = new Map([["value", "Settings"]]);
  const element = {
    hasAttribute: (name) => attrs.has(name),
    setAttribute: (name, value) => attrs.set(name, value),
    getAttribute: (name) => attrs.get(name),
  };
  const doc = {
    documentElement: {},
    body: {},
    createTreeWalker: () => {
      const nodes = [label, script];
      return { nextNode: () => nodes.shift() };
    },
    querySelectorAll: () => [element],
  };
  for (const [locale, settings, voice] of [
    ["ko", "설정", "듣기 시작"],
    ["zh-Hans", "设置", "开始聆听"],
    ["zh-Hant", "設定", "開始聆聽"],
  ]) {
    label.data = "  Settings\n";
    attrs.set("aria-label", "Start listening");
    attrs.set("title", "Settings");
    attrs.set("placeholder", "Settings");
    translateDocument(doc, locale);
    assert.equal(doc.documentElement.lang, locale);
    assert.equal(label.data, settings);
    assert.equal(script.data, "Stop");
    assert.equal(attrs.get("aria-label"), voice);
    assert.equal(attrs.get("title"), settings);
    assert.equal(attrs.get("placeholder"), settings);
    assert.equal(attrs.get("value"), "Settings");
  }
});

// Words that stay the same in every language.
const names = /^(?:Opensky|Dock|ChatGPT|[^\p{L}]*)$/u;
test("everything the app says is translated, and nothing else is kept", () => {
  const { translated, written } = require("./fixtures/ui-strings");
  const { tables } = require("../app/i18n");
  const used = written();
  for (const [locale, table] of Object.entries(tables)) {
    const missing = [...translated()]
      .filter(([text]) => !Object.hasOwn(table, text) && !names.test(text))
      .map(([text, file]) => file + ": " + text);
    assert.deepEqual(missing, [], locale + " is missing these");
    assert.deepEqual(
      Object.keys(table).filter((text) => !used.has(text)),
      [],
      locale + " has translations the app no longer uses",
    );
  }
});
test("translations keep the same gaps to fill in", () => {
  const { tables } = require("../app/i18n");
  const gaps = (text) => (text.match(/\{\w+\}/g) || []).sort();
  for (const table of Object.values(tables))
    for (const [text, translation] of Object.entries(table))
      assert.deepEqual(gaps(translation), gaps(text), text);
});
test("data that is shown later is translated too", () => {
  const { tables } = require("../app/i18n");
  const { services, chatModels } = require("../app/ai");
  const { trouble } = require("../app/trouble");
  const { examples } = require("../app/examples");
  const shown = [
    ...[...services.flatMap((s) => s.models), ...chatModels].map(
      (m) => m.detail,
    ),
    ...examples.flatMap(([title, text]) => [title, text]),
  ];
  const messages = [];
  const tr = (text) => (messages.includes(text) || shown.push(text), text);
  for (const message of [
    "microphone",
    "Allow Accessibility in Settings to control apps.",
    "Windows blocked input",
    "Sign in with ChatGPT",
    "usage limit",
    "Check your API key.",
    "fetch failed",
  ])
    for (const connection of ["chatgpt", "openai", "custom", "ollama"])
      trouble((messages.push(message), message), {
        connection,
        platform: "darwin",
        tr,
      });
  for (const message of ["local server", "still downloading"])
    trouble((messages.push(message), message), {
      connection: "here",
      platform: "win32",
      tr,
    });
  for (const [locale, table] of Object.entries(tables))
    for (const text of shown)
      assert.ok(Object.hasOwn(table, text), locale + ": " + text);
});
