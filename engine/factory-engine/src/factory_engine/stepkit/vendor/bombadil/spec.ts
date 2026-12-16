// The generic spec of `factory fuzz --ui`: Bombadil's shipped defaults minus `noConsoleErrors`
// (a dev or hydration warning is noise, a production build is what is fuzzed) plus one layout
// property. The `@antithesishq/bombadil` imports are resolved by the binary itself; no npm
// install is needed to run this file (Bombadil v0.8.1, MIT, https://github.com/antithesishq/bombadil).
import { always, extract } from "@antithesishq/bombadil";
export {
  noHttpErrorCodes,
  noUncaughtExceptions,
  noUnhandledPromiseRejections,
} from "@antithesishq/bombadil/browser/defaults/properties";
export { defaultActions } from "@antithesishq/bombadil/browser/defaults";

const overflow = extract(
  (s) => s.document.documentElement.scrollWidth - s.window.innerWidth,
);

// No horizontal scroll at the viewport the run uses (1 px of rounding is allowed).
export const noHorizontalOverflow = always(() => (overflow.current ?? 0) <= 1);
