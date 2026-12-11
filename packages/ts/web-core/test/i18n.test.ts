import { describe, expect, expectTypeOf, it, vi } from "vitest";

import {
  browserLanguages,
  canonicalLocale,
  createI18n,
  negotiateLocale,
  type DeepPartialCatalog,
  type MessageKey,
  type PluralKey,
} from "../src/index.js";

const en = {
  common: { save: "Save", cancel: "Cancel" },
  greeting: "Hello, {name}",
  items: { "=0": "No items", one: "{count} item", other: "{count} items" },
  nested: { files: { one: "{count} file in {folder}", other: "{count} files in {folder}" } },
  onlyFallback: "Fallback only",
} as const;

type Catalog = typeof en;

const es: DeepPartialCatalog<Catalog> = {
  common: { save: "Guardar" },
  greeting: "Hola, {name}",
  items: { one: "{count} elemento", other: "{count} elementos" },
};

function make(options: Partial<Parameters<typeof createI18n<Catalog>>[1]> = {}) {
  return createI18n<Catalog>({ "en-US": en, "es-ES": es }, { fallback: "en-US", ...options });
}

describe("typed keys", () => {
  it("derives dotted message and plural keys from the catalog", () => {
    expectTypeOf<"common.save">().toMatchTypeOf<MessageKey<Catalog>>();
    expectTypeOf<"greeting">().toMatchTypeOf<MessageKey<Catalog>>();
    expectTypeOf<"items">().toMatchTypeOf<PluralKey<Catalog>>();
    expectTypeOf<"nested.files">().toMatchTypeOf<PluralKey<Catalog>>();
    expectTypeOf<"common">().not.toMatchTypeOf<MessageKey<Catalog>>();
    expectTypeOf<"common">().not.toMatchTypeOf<PluralKey<Catalog>>();
  });

  it("rejects unknown keys at compile time", () => {
    const i18n = make();
    // @ts-expect-error -- "common.missing" is not a catalog key
    expect(i18n.t("common.missing")).toBe("common.missing");
  });
});

describe("t()", () => {
  it("resolves dotted keys in the active locale", () => {
    const i18n = make();
    expect(i18n.locale).toBe("en-US");
    expect(i18n.t("common.save")).toBe("Save");
    i18n.setLocale("es-ES");
    expect(i18n.t("common.save")).toBe("Guardar");
  });

  it("interpolates {name} placeholders and leaves unknown ones intact", () => {
    const i18n = make();
    expect(i18n.t("greeting", { name: "Ada" })).toBe("Hello, Ada");
    expect(i18n.t("greeting")).toBe("Hello, {name}");
    expect(i18n.t("greeting", { other: "x" })).toBe("Hello, {name}");
    expect(i18n.t("greeting", { name: 42 })).toBe("Hello, 42");
  });

  it("does not interpret markup or nested placeholders in values", () => {
    const i18n = make();
    expect(i18n.t("greeting", { name: "<b>{name}</b>" })).toBe("Hello, <b>{name}</b>");
  });

  it("falls back to the fallback catalog for missing entries", () => {
    const i18n = make();
    i18n.setLocale("es");
    expect(i18n.t("common.cancel")).toBe("Cancel");
    expect(i18n.t("onlyFallback")).toBe("Fallback only");
  });

  it("returns the key and reports missing keys", () => {
    const onMissingKey = vi.fn();
    const i18n = make({ onMissingKey });
    expect(i18n.t("common" as MessageKey<Catalog>)).toBe("common");
    expect(i18n.t("__proto__.x" as MessageKey<Catalog>)).toBe("__proto__.x");
    expect(onMissingKey).toHaveBeenCalledWith("common", "en-US");
  });
});

describe("plural()", () => {
  it("uses Intl.PluralRules categories with a localized {count}", () => {
    const i18n = make();
    expect(i18n.plural("items", 1)).toBe("1 item");
    expect(i18n.plural("items", 2)).toBe("2 items");
    expect(i18n.plural("items", 1234)).toBe("1,234 items");
  });

  it("prefers exact =N forms", () => {
    expect(make().plural("items", 0)).toBe("No items");
  });

  it("formats {count} in the catalog's own locale and merges params", () => {
    const i18n = make();
    i18n.setLocale("es-ES");
    expect(i18n.plural("items", 1)).toBe("1 elemento");
    expect(i18n.plural("items", 3)).toBe("3 elementos");
    expect(i18n.plural("nested.files", 2, { folder: "docs" })).toBe("2 files in docs");
  });

  it("falls back to `other` when the category form is absent", () => {
    const i18n = createI18n({ en: { n: { other: "{count} things" } } }, { fallback: "en" });
    expect(i18n.plural("n", 1)).toBe("1 things");
  });

  it("returns the key when no form exists", () => {
    const onMissingKey = vi.fn();
    const i18n = createI18n({ en: { n: { few: "few" }, s: "flat" } }, { fallback: "en", onMissingKey });
    expect(i18n.plural("n" as never, 5)).toBe("n");
    expect(i18n.plural("s" as never, 5)).toBe("s");
    expect(onMissingKey).toHaveBeenCalledTimes(2);
  });

  it("uses language-specific categories", () => {
    const i18n = createI18n(
      { en: { n: { other: "x" } }, pl: { n: { one: "one", few: "few", many: "many", other: "other" } } },
      { fallback: "en" },
    );
    const pl = i18n.forLocale("pl");
    expect([1, 2, 5, 22].map((n) => pl.plural("n", n))).toEqual(["one", "few", "many", "few"]);
  });
});

describe("locale registry", () => {
  it("registerLocale adds a locale at runtime with derived metadata", () => {
    const i18n = make();
    expect(i18n.hasLocale("ar")).toBe(false);
    i18n.registerLocale("ar", { common: { save: "حفظ" } });
    i18n.registerLocale("fr_fr", { common: { save: "Enregistrer" } }, { label: "Français" });
    expect(i18n.hasLocale("ar")).toBe(true);
    expect(i18n.hasLocale("fr-FR")).toBe(true);
    expect(i18n.locales()).toEqual(
      expect.arrayContaining([
        { tag: "ar", label: "ar", dir: "rtl" },
        { tag: "fr-FR", label: "Français", dir: "ltr" },
        { tag: "en-US", label: "en-US", dir: "ltr" },
      ]),
    );
    expect(i18n.setLocale("fr")).toBe("fr-FR");
    expect(i18n.t("common.save")).toBe("Enregistrer");
    expect(i18n.t("common.cancel")).toBe("Cancel");
  });

  it("rejects invalid tags and non-object catalogs", () => {
    const i18n = make();
    expect(() => i18n.registerLocale("not a tag!", {})).toThrow(RangeError);
    expect(() => i18n.registerLocale("de", null as never)).toThrow(TypeError);
    expect(i18n.hasLocale("??")).toBe(false);
  });

  it("requires a catalog for the fallback locale", () => {
    expect(() => createI18n({ en: en }, { fallback: "de" })).toThrow(RangeError);
    expect(() => createI18n({ en: en }, { fallback: "" })).toThrow(RangeError);
  });

  it("detects the initial locale", () => {
    expect(make({ detect: () => ["es-MX", "en"] }).locale).toBe("es-ES");
    expect(make({ detect: () => "fr-CA,es;q=0.5" }).locale).toBe("es-ES");
    expect(make({ detect: () => null }).locale).toBe("en-US");
  });

  it("notifies subscribers only on real changes", () => {
    const i18n = make();
    const listener = vi.fn();
    const unsubscribe = i18n.subscribe(listener);
    expect(i18n.setLocale("en-US")).toBe("en-US");
    expect(listener).not.toHaveBeenCalled();
    i18n.setLocale(["es"]);
    expect(listener).toHaveBeenCalledWith("es-ES");
    unsubscribe();
    i18n.setLocale("en");
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("forLocale returns an independent frozen translator", () => {
    const i18n = make();
    const translator = i18n.forLocale("es-ES");
    expect(Object.isFrozen(translator)).toBe(true);
    expect(translator.locale).toBe("es-ES");
    expect(translator.t("greeting", { name: "Ada" })).toBe("Hola, Ada");
    expect(i18n.locale).toBe("en-US");
  });
});

describe("negotiateLocale", () => {
  const available = ["en-US", "es", "pt-BR"];

  it("matches exact tags case-insensitively and returns the available spelling", () => {
    expect(negotiateLocale("EN-us", available, "en-US")).toBe("en-US");
    expect(negotiateLocale(["pt_br"], available, "en-US")).toBe("pt-BR");
  });

  it("truncates subtags, then matches by language", () => {
    expect(negotiateLocale("es-419", available, "en-US")).toBe("es");
    expect(negotiateLocale("pt-PT", available, "en-US")).toBe("pt-BR");
    expect(negotiateLocale("en-GB", available, "es")).toBe("en-US");
  });

  it("honours Accept-Language q-values and order", () => {
    expect(negotiateLocale("de;q=0.9, es;q=0.4, pt;q=0.8", available, "en-US")).toBe("pt-BR");
    expect(negotiateLocale("es, pt", available, "en-US")).toBe("es");
    expect(negotiateLocale("pt;q=0, es;q=0.1", available, "en-US")).toBe("es");
  });

  it("ignores invalid, wildcard and out-of-range entries", () => {
    expect(negotiateLocale("*, !!, es;q=2", available, "en-US")).toBe("en-US");
    expect(negotiateLocale(null, available, "en-US")).toBe("en-US");
    expect(negotiateLocale(undefined, available, "en-US")).toBe("en-US");
    expect(negotiateLocale([], available, "en-US")).toBe("en-US");
  });

  it("caps oversized headers", () => {
    const header = `${"x-".repeat(5000)},es`;
    expect(negotiateLocale(header, available, "en-US")).toBe("en-US");
  });
});

describe("helpers", () => {
  it("canonicalLocale normalizes or rejects", () => {
    expect(canonicalLocale("en_us")).toBe("en-US");
    expect(canonicalLocale(" ")).toBeNull();
    expect(canonicalLocale("*")).toBeNull();
    expect(canonicalLocale("not a tag")).toBeNull();
  });

  it("browserLanguages reads navigator when present", () => {
    vi.stubGlobal("navigator", { languages: ["es-ES", "en"] });
    expect(browserLanguages()).toEqual(["es-ES", "en"]);
    vi.stubGlobal("navigator", { languages: [], language: "fr" });
    expect(browserLanguages()).toEqual(["fr"]);
    vi.stubGlobal("navigator", {});
    expect(browserLanguages()).toEqual([]);
    vi.unstubAllGlobals();
  });
});
