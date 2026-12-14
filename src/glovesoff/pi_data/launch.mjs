// Keep potentially private plan/focus text off the OS command line.
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";
const [, , cli, ...args] = process.argv;
const note = readFileSync(0, "utf8");
process.argv = [process.execPath, cli, ...args, ...(note ? ["--scoping-note", note] : [])];
await import(pathToFileURL(cli).href);
