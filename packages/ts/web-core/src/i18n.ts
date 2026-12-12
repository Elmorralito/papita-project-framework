/** A message catalog: nested objects whose leaves are message templates. */
export type DeepStringRecord = { readonly [key: string]: string | DeepStringRecord };

/** Catalog for a non-fallback locale: missing entries fall back to the fallback catalog. */
export type DeepPartialCatalog<C> = {
  readonly [K in keyof C]?: C[K] extends string ? string : DeepPartialCatalog<C[K]>;
};

/** Dotted path to every leaf message, e.g. `"common.save"`. */
export type MessageKey<C> = {
  [K in keyof C & string]: C[K] extends string
    ? K
    : C[K] extends DeepStringRecord
      ? `${K}.${MessageKey<C[K]>}`
      : never;
}[keyof C & string];

/** Dotted path to every subtree that has an `other` plural form. */
export type PluralKey<C> = {
  [K in keyof C & string]: C[K] extends string
    ? never
    : C[K] extends { readonly other: string }
      ? K | `${K}.${PluralKey<C[K]>}`
      : C[K] extends DeepStringRecord
        ? `${K}.${PluralKey<C[K]>}`
        : never;
}[keyof C & string];

export type MessageParams = Readonly<Record<string, string | number>>;

export interface LocaleInfo {
  /** Canonical BCP-47 tag (`en-US`). */
  tag: string;
  /** Human label for a language switcher (typically written in that language). */
  label: string;
  dir: "ltr" | "rtl";
}

export interface LocaleRegistration {
  label?: string;
  dir?: "ltr" | "rtl";
}

export interface CreateI18nOptions {
  /** Locale used when nothing else matches; its catalog must be complete. */
  fallback: string;
  /** Preferred locales (e.g. `navigator.languages` or an `Accept-Language` header). */
  detect?: () => string | readonly string[] | null | undefined;
  /** Called when a key is missing from both the active and fallback catalogs. */
  onMissingKey?: (key: string, locale: string) => void;
}

export interface Translator<C> {
  readonly locale: string;
  /** Look up `key` and replace `{name}` placeholders. Output is not escaped; render it as text. */
  t(key: MessageKey<C>, params?: MessageParams): string;
  /**
   * Pick a plural form under `key` for `count` (`=N` exact match, then the `Intl.PluralRules`
   * category, then `other`). `{count}` is replaced with the locale-formatted number.
   */
  plural(key: PluralKey<C>, count: number, params?: MessageParams): string;
}

export interface I18n<C> extends Translator<C> {
  readonly fallback: string;
  /** Negotiate and activate a locale; returns the tag that was applied. */
  setLocale(requested: string | readonly string[]): string;
  registerLocale(tag: string, catalog: C | DeepPartialCatalog<C>, info?: LocaleRegistration): void;
  hasLocale(tag: string): boolean;
  locales(): readonly LocaleInfo[];
  /** Stateless translator for one locale (safe for per-request server rendering). */
  forLocale(requested: string | readonly string[]): Translator<C>;
  /** Notify on active-locale changes; returns an unsubscribe function. */
  subscribe(listener: (locale: string) => void): () => void;
}

const MAX_ACCEPT_LENGTH = 4096;
const MAX_ACCEPT_ENTRIES = 32;
const RTL_LANGUAGES = new Set(["ar", "ckb", "dv", "fa", "he", "ps", "sd", "ug", "ur", "yi"]);

/** Canonicalize a BCP-47 tag (`en_us` -> `en-US`); `null` when invalid. */
export function canonicalLocale(tag: string): string | null {
  const candidate = tag.trim().replaceAll("_", "-");
  if (candidate === "" || candidate === "*") return null;
  try {
    return Intl.getCanonicalLocales(candidate)[0] ?? null;
  } catch {
    return null;
  }
}

function primaryLanguage(tag: string): string {
  return (tag.split("-")[0] ?? tag).toLowerCase();
}

function parseAccepted(accepted: string | readonly string[] | null | undefined): string[] {
  if (accepted === null || accepted === undefined) return [];
  if (typeof accepted !== "string") {
    return accepted.slice(0, MAX_ACCEPT_ENTRIES).filter((t): t is string => typeof t === "string");
  }
  const weighted: { tag: string; q: number; index: number }[] = [];
  const entries = accepted.slice(0, MAX_ACCEPT_LENGTH).split(",").slice(0, MAX_ACCEPT_ENTRIES);
  entries.forEach((entry, index) => {
    const [rawTag = "", ...rawParams] = entry.split(";");
    let q = 1;
    for (const param of rawParams) {
      const match = /^\s*q\s*=\s*([0-9.]+)\s*$/i.exec(param);
      if (match) q = Number.parseFloat(match[1]!);
    }
    if (Number.isFinite(q) && q > 0 && q <= 1) weighted.push({ tag: rawTag.trim(), q, index });
  });
  weighted.sort((a, b) => b.q - a.q || a.index - b.index);
  return weighted.map((w) => w.tag);
}

/**
 * Choose the best available locale for a list of preferences.
 *
 * `accepted` is an `Accept-Language` header or an ordered tag list. For each preference, in
 * order: exact match, then progressively truncated tag (`es-419` -> `es`), then any available
 * locale with the same language. Returns an entry of `available` as given, or `fallback`.
 */
export function negotiateLocale(
  accepted: string | readonly string[] | null | undefined,
  available: readonly string[],
  fallback: string,
): string {
  const byCanonical = new Map<string, string>();
  for (const tag of available) {
    const canonical = canonicalLocale(tag);
    if (canonical !== null && !byCanonical.has(canonical.toLowerCase())) {
      byCanonical.set(canonical.toLowerCase(), tag);
    }
  }
  for (const raw of parseAccepted(accepted)) {
    const canonical = canonicalLocale(raw);
    if (canonical === null) continue;
    const subtags = canonical.split("-");
    for (let n = subtags.length; n > 0; n -= 1) {
      const hit = byCanonical.get(subtags.slice(0, n).join("-").toLowerCase());
      if (hit !== undefined) return hit;
    }
    const language = primaryLanguage(canonical);
    for (const [key, original] of byCanonical) {
      if (primaryLanguage(key) === language) return original;
    }
  }
  return fallback;
}

/** `navigator.languages` when running in a browser, otherwise an empty list. */
export function browserLanguages(): readonly string[] {
  const nav = (globalThis as { navigator?: { languages?: readonly string[]; language?: string } }).navigator;
  if (nav?.languages && nav.languages.length > 0) return nav.languages;
  return nav?.language ? [nav.language] : [];
}

type Node = string | DeepStringRecord | undefined;

function resolveNode(catalog: DeepStringRecord | undefined, key: string): Node {
  let node: Node = catalog;
  for (const segment of key.split(".")) {
    if (node === undefined || typeof node === "string" || !Object.hasOwn(node, segment)) return undefined;
    node = node[segment];
  }
  return node;
}

function interpolate(template: string, params: MessageParams | undefined): string {
  if (!params) return template;
  return template.replace(/\{([A-Za-z0-9_]+)\}/g, (match, name: string) =>
    Object.hasOwn(params, name) ? String(params[name]) : match,
  );
}

/**
 * Typed message catalogs with a runtime locale registry.
 *
 * @example
 * const en = { greeting: "Hello, {name}", items: { one: "{count} item", other: "{count} items" } };
 * const i18n = createI18n({ "en-US": en, "es-ES": es }, { fallback: "en-US", detect: browserLanguages });
 * i18n.t("greeting", { name: "Ada" });
 * i18n.plural("items", 3);
 */
export function createI18n<C extends DeepStringRecord>(
  catalogs: Readonly<Record<string, C | DeepPartialCatalog<C>>>,
  options: CreateI18nOptions,
): I18n<C> {
  const store = new Map<string, { info: LocaleInfo; catalog: DeepStringRecord }>();
  const listeners = new Set<(locale: string) => void>();
  const pluralRules = new Map<string, Intl.PluralRules>();
  const numberFormats = new Map<string, Intl.NumberFormat>();

  function register(tag: string, catalog: unknown, info: LocaleRegistration = {}): void {
    const canonical = canonicalLocale(tag);
    if (canonical === null) throw new RangeError(`createI18n: invalid locale tag "${tag}".`);
    if (catalog === null || typeof catalog !== "object") {
      throw new TypeError(`createI18n: catalog for "${canonical}" must be an object.`);
    }
    store.set(canonical, {
      catalog: catalog as DeepStringRecord,
      info: {
        tag: canonical,
        label: info.label ?? canonical,
        dir: info.dir ?? (RTL_LANGUAGES.has(primaryLanguage(canonical)) ? "rtl" : "ltr"),
      },
    });
  }

  for (const [tag, catalog] of Object.entries(catalogs)) register(tag, catalog);

  const canonicalFallback = canonicalLocale(options.fallback);
  if (canonicalFallback === null || !store.has(canonicalFallback)) {
    throw new RangeError(`createI18n: fallback locale "${options.fallback}" has no catalog.`);
  }
  const fallback: string = canonicalFallback;

  const negotiate = (requested: string | readonly string[] | null | undefined): string =>
    negotiateLocale(requested, [...store.keys()], fallback);

  let active = negotiate(options.detect?.());

  function rulesFor(locale: string): Intl.PluralRules {
    let rules = pluralRules.get(locale);
    if (!rules) {
      rules = new Intl.PluralRules(locale);
      pluralRules.set(locale, rules);
    }
    return rules;
  }

  function formatCount(locale: string, count: number): string {
    let format = numberFormats.get(locale);
    if (!format) {
      format = new Intl.NumberFormat(locale);
      numberFormats.set(locale, format);
    }
    return format.format(count);
  }

  function chain(locale: string): string[] {
    return locale === fallback ? [locale] : [locale, fallback];
  }

  function missing(key: string, locale: string): string {
    options.onMissingKey?.(key, locale);
    return key;
  }

  function translate(locale: string, key: string, params?: MessageParams): string {
    for (const tag of chain(locale)) {
      const node = resolveNode(store.get(tag)?.catalog, key);
      if (typeof node === "string") return interpolate(node, params);
    }
    return missing(key, locale);
  }

  function pluralize(locale: string, key: string, count: number, params?: MessageParams): string {
    for (const tag of chain(locale)) {
      const node = resolveNode(store.get(tag)?.catalog, key);
      if (node === undefined || typeof node === "string") continue;
      const category = rulesFor(tag).select(count);
      const pick = (name: string): string | undefined => {
        const value = Object.hasOwn(node, name) ? node[name] : undefined;
        return typeof value === "string" ? value : undefined;
      };
      const template = pick(`=${String(count)}`) ?? pick(category) ?? pick("other");
      if (template !== undefined) {
        return interpolate(template, { ...params, count: formatCount(tag, count) });
      }
    }
    return missing(key, locale);
  }

  function translatorFor(locale: string): Translator<C> {
    return Object.freeze({
      locale,
      t: (key: MessageKey<C>, params?: MessageParams) => translate(locale, key, params),
      plural: (key: PluralKey<C>, count: number, params?: MessageParams) =>
        pluralize(locale, key, count, params),
    });
  }

  return {
    fallback,
    get locale() {
      return active;
    },
    t: (key, params) => translate(active, key, params),
    plural: (key, count, params) => pluralize(active, key, count, params),
    setLocale(requested) {
      const next = negotiate(requested);
      if (next !== active) {
        active = next;
        for (const listener of [...listeners]) listener(next);
      }
      return next;
    },
    registerLocale: (tag, catalog, info) => register(tag, catalog, info),
    hasLocale: (tag) => {
      const canonical = canonicalLocale(tag);
      return canonical !== null && store.has(canonical);
    },
    locales: () => [...store.values()].map((entry) => ({ ...entry.info })),
    forLocale: (requested) => translatorFor(negotiate(requested)),
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
