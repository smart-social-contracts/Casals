// Pieces of the Activity page's sentences, from event payloads that hold what a caller sent: a value may not be the
// shape the sentence expects, and a sentence never throws for it. Pure: unit-tested with node:test.

import { payloadValueText } from './eventPayload.ts';

/** A list of names as "a, b"; anything else (an object, a shortened value, text) as its payload text. */
export function listText(v: unknown): string {
  if (Array.isArray(v) && v.every((x) => typeof x === 'string')) return v.join(', ');
  return payloadValueText(v);
}

/** `sentence()`, or the event's own text when building it fails: one odd event never breaks the list. */
export function safeSentence(sentence: () => string, fallback: () => string): string {
  try {
    return sentence();
  } catch {
    return fallback();
  }
}
