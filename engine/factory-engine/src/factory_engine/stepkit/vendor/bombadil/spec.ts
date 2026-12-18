// The generic spec of `factory fuzz --ui`: Bombadil's shipped defaults minus `noConsoleErrors`
// (a dev or hydration warning is noise, a production build is what is fuzzed) plus one layout
// property. The `@antithesishq/bombadil` imports are resolved by the binary itself; no npm
// install is needed to run this file (Bombadil v0.8.1, MIT, https://github.com/antithesishq/bombadil).
import { actions, always, extract } from "@antithesishq/bombadil";
import { weighted } from "@antithesishq/bombadil/browser";
import {
  clicks,
  inputs,
  navigation,
  scroll,
  waitOnce,
} from "@antithesishq/bombadil/browser/defaults/actions";
export {
  noHttpErrorCodes,
  noUncaughtExceptions,
  noUnhandledPromiseRejections,
} from "@antithesishq/bombadil/browser/defaults/properties";

// Bombadil's default actions rarely complete a form: `inputs` types 1-100 random unicode
// characters (a real form refuses them: too long, not a name), and a click on any link between
// two fields throws the half-filled form away. So a run never sees what a VALID submit does
// (an error that stays after the second submit, a duplicate, a stale list). While focus is in a
// form, `formActions` stays in it: short plain words, Tab to the next control, Enter or Space to
// submit, and only now and then a click or scroll to leave. Everywhere else the defaults apply.
const inForm = extract((s) => {
  const e = s.document.activeElement;
  return !!e && e !== s.document.body && !!e.closest("form");
});
const textField = extract((s) => {
  const e = s.document.activeElement;
  return e instanceof HTMLTextAreaElement ||
    (e instanceof HTMLInputElement && ["text", "search", ""].includes(e.type));
});
const plainText = actions(() =>
  textField.current ? [{ TypeText: { text: { Regexp: "[a-z]{2,8}( [a-z]{2,8}){0,2}" } } }] : [],
);
const formKeys = weighted([
  [40, { PressKey: { code: 9 } }],
  [12, { PressKey: { code: 13 } }],
  [4, { PressKey: { code: 32 } }],
]);
const formActions = weighted([
  [60, plainText],
  [40, formKeys],
  [6, clicks],
  [2, scroll],
]);
const normalActions = weighted([
  [100, clicks],
  [100, inputs],
  [50, scroll],
  [10, navigation],
  [1, waitOnce],
]);
export const defaultActions = actions(() =>
  (inForm.current ? formActions : normalActions).generate(),
);

// HTML pages only: Bombadil follows links to an RSS feed or a CSV, which the browser shows
// in its own viewer and which has no layout of ours to judge.
const overflow = extract((s) =>
  s.document.contentType === "text/html"
    ? s.document.documentElement.scrollWidth - s.window.innerWidth
    : 0,
);

// No horizontal scroll at the viewport the run uses (1 px of rounding is allowed).
export const noHorizontalOverflow = always(() => (overflow.current ?? 0) <= 1);
