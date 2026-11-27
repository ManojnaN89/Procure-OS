import type { KeyboardEvent, ReactNode } from "react";
import { cn } from "../../lib/utils";

type Tab = { id: string; label: string };
type Group = { title?: string; tabs: Tab[] };

/**
 * A strip of tabs with the tab, tablist and tabpanel roles. Tabs may sit in titled groups (one tablist each); the
 * arrow keys, Home and End move through every tab of the strip, and only the selected tab is in the Tab order.
 */
export function Tabs({
	id,
	groups,
	active,
	onChange,
	vertical = false,
	label,
	className,
}: {
	id: string;
	label?: string;
	groups: Group[];
	active: string;
	onChange: (tab: string) => void;
	vertical?: boolean;
	className?: string;
}) {
	const all = groups.flatMap((g) => g.tabs);
	function move(e: KeyboardEvent<HTMLButtonElement>, from: number) {
		const keys: Record<string, number> = {
			ArrowRight: from + 1,
			ArrowDown: from + 1,
			ArrowLeft: from - 1,
			ArrowUp: from - 1,
			Home: 0,
			End: all.length - 1,
		};
		if (!(e.key in keys)) return;
		e.preventDefault();
		const next = all[(keys[e.key] + all.length) % all.length];
		onChange(next.id);
		document.getElementById(tabId(id, next.id))?.focus();
	}
	return (
		<div className={className}>
			{groups.map((g) => (
				<div key={g.title ?? "tabs"} className="mb-4 last:mb-0">
					{g.title ? (
						<div className="mb-1 px-2 text-xs text-muted-foreground">
							{g.title}
						</div>
					) : null}
					<div
						role="tablist"
						aria-label={g.title ?? label}
						aria-orientation={vertical ? "vertical" : "horizontal"}
						className={cn("flex flex-wrap gap-1", vertical && "lg:flex-col")}
					>
						{g.tabs.map((t) => {
							const on = t.id === active;
							return (
								<button
									key={t.id}
									id={tabId(id, t.id)}
									type="button"
									role="tab"
									aria-selected={on}
									aria-controls={panelId(id, t.id)}
									tabIndex={on ? 0 : -1}
									onClick={() => onChange(t.id)}
									onKeyDown={(e) =>
										move(
											e,
											all.findIndex((x) => x.id === t.id),
										)
									}
									className={cn(
										"min-h-9 cursor-pointer rounded-md px-3 py-1.5 text-left text-sm transition-colors",
										on
											? "bg-primary/10 font-medium text-primary"
											: "border border-border bg-background text-foreground hover:bg-muted",
										vertical &&
											!on &&
											"lg:border-transparent lg:bg-transparent",
									)}
								>
									{t.label}
								</button>
							);
						})}
					</div>
				</div>
			))}
		</div>
	);
}

/** The panel of the selected tab, named by its tab. */
export function TabPanel({
	id,
	tab,
	children,
	className,
}: {
	id: string;
	tab: string;
	children: ReactNode;
	className?: string;
}) {
	return (
		<div
			role="tabpanel"
			id={panelId(id, tab)}
			aria-labelledby={tabId(id, tab)}
			className={className}
		>
			{children}
		</div>
	);
}

const tabId = (id: string, tab: string) => `${id}-tab-${tab}`;
const panelId = (id: string, tab: string) => `${id}-panel-${tab}`;
