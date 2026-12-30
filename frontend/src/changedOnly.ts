/** The fields of `now` that differ from `before`: what this form changed. Someone else may have
 *  changed the others since it was opened. */
export function changedOnly<T extends object>(before: T, now: T): Partial<T> {
  const keys = Object.keys(now) as (keyof T)[];
  return Object.fromEntries(
    keys.filter((k) => JSON.stringify(now[k]) !== JSON.stringify(before[k])).map((k) => [k, now[k]]),
  ) as Partial<T>;
}
