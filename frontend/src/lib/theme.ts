// Light and dark, the same choice as the main app: its localStorage key, and data-theme on the page.

const KEY = "procureos_theme";

function choice(): string {
	try {
		return localStorage.getItem(KEY) || "auto";
	} catch {
		return "auto";
	}
}

const systemDark = () =>
	window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;

export function isDark(): boolean {
	return document.documentElement.dataset.theme === "dark";
}

function apply(dark: boolean) {
	document.documentElement.dataset.theme = dark ? "dark" : "light";
	document.dispatchEvent(new CustomEvent("themechange"));
}

export function toggleTheme() {
	const dark = !isDark();
	apply(dark);
	try {
		localStorage.setItem(KEY, dark ? "dark" : "light");
	} catch {
		/* storage blocked: the choice lasts until reload */
	}
}

/** While the choice is "auto", follow the system. */
export function followSystem() {
	window
		.matchMedia?.("(prefers-color-scheme: dark)")
		.addEventListener("change", () => {
			if (choice() === "auto") apply(systemDark());
		});
}
