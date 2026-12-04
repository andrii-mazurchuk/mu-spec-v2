// The bundle entry (S-251): the one module importing both the page's start and the action wiring.
// Running the bundle runs its one statement once per page load, so a reloaded page starts with a new
// tracker. The inline module script runs after parsing, so document.body exists here; wireActions is
// passed to start, which calls it, never called here.

import { start } from "./page";
import { wireActions } from "./actionwire";

start(document.body, wireActions);
