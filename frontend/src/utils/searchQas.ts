interface Searchable {
  question: string;
  alt_questions: string[];
  answer: string;
}

/** The Q&As that contain every word typed, in any order. Those asked that way come before those
 *  that only say it in their answer; otherwise the order stays. */
export function searchQas<T extends Searchable>(qas: T[], typed: string): T[] {
  const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return qas;
  const asked: T[] = [];
  const said: T[] = [];
  for (const qa of qas) {
    const ways = [qa.question, ...qa.alt_questions].join('\n').toLowerCase();
    if (words.every((w) => ways.includes(w))) asked.push(qa);
    else {
      const all = `${ways}\n${qa.answer.toLowerCase()}`;
      if (words.every((w) => all.includes(w))) said.push(qa);
    }
  }
  return [...asked, ...said];
}
