// Says whether dist/ is missing or older than the source it is built from. Run: npm run check:dist
// (exit 1 when the admin app at /admin would be missing or out of date; fix with: npm run build).
import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const newest = (dir) =>
	readdirSync(dir, { withFileTypes: true }).reduce((latest, e) => {
		const p = join(dir, e.name);
		return Math.max(latest, e.isDirectory() ? newest(p) : statSync(p).mtimeMs);
	}, 0);

const built = join("dist", "index.html");
if (!existsSync(built)) {
	console.error(
		"frontend/dist is missing: /admin will answer 404. Run: npm run build",
	);
	process.exit(1);
}
const sources = [
	newest("src"),
	statSync("index.html").mtimeMs,
	statSync("package.json").mtimeMs,
];
if (Math.max(...sources) > statSync(built).mtimeMs) {
	console.error(
		"frontend/dist is older than the source: /admin shows an old build. Run: npm run build",
	);
	process.exit(1);
}
console.log("frontend/dist is up to date.");
