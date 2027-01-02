/** "Chrome on Windows" out of the long text a browser sends about itself. */
export function deviceName(agent: string): { name: string; phone: boolean } {
  const has = (re: RegExp) => re.test(agent);
  // Order matters: most browsers also claim to be Chrome and Safari.
  const browser = has(/Instagram/)
    ? 'Instagram app'
    : has(/FBAN|FBAV/)
      ? 'Facebook app'
      : has(/Edg(e|A|iOS)?\//)
        ? 'Edge'
        : has(/OPR\/|Opera/)
          ? 'Opera'
          : has(/SamsungBrowser/)
            ? 'Samsung browser'
            : has(/Firefox|FxiOS/)
              ? 'Firefox'
              : has(/Chrome|CriOS/)
                ? 'Chrome'
                : has(/Safari/)
                  ? 'Safari'
                  : '';
  const system = has(/iPhone|iPod/)
    ? 'iPhone'
    : has(/iPad/)
      ? 'iPad'
      : has(/Android/)
        ? 'Android'
        : has(/Windows/)
          ? 'Windows'
          : has(/CrOS/)
            ? 'Chromebook'
            : has(/Mac OS X|Macintosh/)
              ? 'Mac'
              : has(/Linux/)
                ? 'Linux'
                : '';
  const name = browser && system ? `${browser} on ${system}` : browser || system || 'Unknown browser';
  return { name, phone: /iPhone|iPad|Android/.test(system) };
}
