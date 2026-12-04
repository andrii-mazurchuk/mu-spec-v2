// Run, never built, by dashcheck.forms.read_tables (S-473) with `bun run check/printtables.ts` from
// the page source root: prints the page's four action tables as one JSON object on stdout.

import { ACTION_NAMES } from "../src/actions";
import { CONTROL_VIEWS } from "../src/effects";
import { CONFIRM_KEYS, REFUSAL_FORMS } from "../src/outcome";

console.log(JSON.stringify({
  action_names: ACTION_NAMES,
  confirm_keys: CONFIRM_KEYS,
  refusal_forms: REFUSAL_FORMS,
  control_views: CONTROL_VIEWS,
}));
