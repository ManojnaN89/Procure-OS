import { useQueryClient } from "@tanstack/react-query";
import {
	Link,
	Outlet,
	useNavigate,
	useRouterState,
} from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { logout } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { can, useMe } from "../lib/me";
import { pendingCounts, usePending } from "../lib/pending";
import { isDark, toggleTheme } from "../lib/theme";
import { cn } from "../lib/utils";
import { DevSwitcher } from "./dev-switcher";
import { AutomationControl } from "./kill-switch";
import { Button } from "./ui/button";

type NavItem = {
	to: string;
	label: string;
	show: (permissions: string[]) => boolean;
	group?: string;
};

const any =
	(...actions: string[]) =>
	(p: string[]) =>
		actions.some((a) => p.includes(a));

const DECIDE = [
	"request.approve",
	"po.approve",
	"invoice.approve",
	"payment.approve",
	"rfq.send",
	"supplier.activate",
];

const NAV: NavItem[] = [
	{ to: "/", label: "Home", show: () => true },
	{
		to: "/approvals",
		label: "Approvals",
		show: any(...DECIDE),
		group: "Decisions",
	},
	{
		to: "/setup",
		label: "Company setup",
		show: any("admin.users", "admin.rules", "admin.settings"),
		group: "Company",
	},
	{
		to: "/automation",
		label: "Automation",
		show: any("admin.settings"),
		group: "Company",
	},
	{
		to: "/audit",
		label: "Audit",
		show: any("audit.view"),
		group: "Records and logs",
	},
	{
		to: "/runs",
		label: "Agent runs",
		show: any("audit.view"),
		group: "Records and logs",
	},
	{
		to: "/decisions",
		label: "Rule decisions",
		show: any("audit.view"),
		group: "Records and logs",
	},
	{
		to: "/model-calls",
		label: "Model calls",
		show: any("audit.view"),
		group: "Records and logs",
	},
	{ to: "/rules", label: "Rules", show: any("admin.rules"), group: "Advanced" },
	{ to: "/users", label: "Users", show: any("admin.users"), group: "Advanced" },
];

// What each page needs. A person who opens one by its address without the right gets a message, not a failed request.
const NEEDS: [string, string[], string][] = [
	[
		"/approvals",
		DECIDE,
		"people who decide requests, orders, invoices and payments",
	],
	["/rules", ["admin.rules"], "the administrator"],
	["/users", ["admin.users"], "the administrator"],
	["/audit", ["audit.view"], "the administrator and auditors"],
	["/runs", ["audit.view"], "the administrator and auditors"],
	["/decisions", ["audit.view"], "the administrator and auditors"],
	["/model-calls", ["audit.view"], "the administrator and auditors"],
];

function NoAccess({ who, role }: { who: string; role?: string }) {
	return (
		<div className="max-w-xl rounded-lg border border-border bg-background p-6">
			<h1 className="text-lg font-semibold">This page is not for your role</h1>
			<p className="mt-2 text-sm text-muted-foreground">
				It is for {who}
				{role ? `; you are signed in as ${role}` : ""}. Everything you do day to
				day is in the main app.
			</p>
			<a
				href="/"
				className="mt-4 inline-block rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground"
			>
				Back to the app
			</a>
		</div>
	);
}

// What a company not yet live is told on every page (D-04, D-05).
const BANNERS: Record<string, string> = {
	setup: "Setup: what you do here is test data. It is archived at cutover.",
	cutover: "Cutover: loading open documents. Sign-in opens at go-live.",
};

function ThemeButton() {
	const [dark, setDark] = useState(isDark());
	useEffect(() => {
		const sync = () => setDark(isDark());
		document.addEventListener("themechange", sync);
		return () => document.removeEventListener("themechange", sync);
	}, []);
	return (
		<Button
			variant="outline"
			aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
			title={dark ? "Switch to light theme" : "Switch to dark theme"}
			onClick={toggleTheme}
		>
			<span aria-hidden="true">{dark ? "☀" : "☾"}</span>
		</Button>
	);
}

export function Shell() {
	const me = useMe();
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const [open, setOpen] = useState(false);
	const permissions = me.data?.permissions ?? [];
	const items = NAV.filter((n) => n.show(permissions));
	const counts = pendingCounts(usePending().data);
	const path = useRouterState({ select: (st) => st.location.pathname });
	const blocked = NEEDS.find(
		([prefix, needs]) =>
			me.data !== undefined &&
			(path === prefix || path.startsWith(`${prefix}/`)) &&
			!needs.some((a) => permissions.includes(a)),
	);

	async function signOut() {
		await logout();
		queryClient.clear();
		navigate({ to: "/login" });
	}

	const grouped: { title?: string; items: NavItem[] }[] = [];
	for (const n of items) {
		const last = grouped[grouped.length - 1];
		if (last && last.title === n.group) last.items.push(n);
		else grouped.push({ title: n.group, items: [n] });
	}
	const nav = (
		<nav className="flex flex-col gap-1 p-3" aria-label="Main">
			{grouped.map((g) => (
				<div key={g.title ?? "top"} className="flex flex-col gap-1">
					{g.title ? (
						<div className="mt-4 mb-0.5 px-3 text-xs font-semibold text-muted-foreground">
							{g.title}
						</div>
					) : null}
					{g.items.map((n) => (
						<Link
							key={n.to}
							to={n.to}
							onClick={() => setOpen(false)}
							className="rounded-md px-3 py-2 text-sm font-medium text-foreground hover:bg-muted hover:text-foreground"
							activeProps={{
								className:
									"bg-primary/10 font-semibold text-primary shadow-[inset_3px_0_0_var(--primary)]",
							}}
							activeOptions={{ exact: n.to === "/" }}
						>
							{n.label}
							{n.to === "/setup" && counts.forMe > 0 ? (
								<span
									role="status"
									aria-label={`${counts.forMe} ${counts.forMe === 1 ? "change" : "changes"} waiting for you`}
									className="ml-2 inline-flex min-w-5 items-center justify-center rounded-full bg-warning-soft px-1.5 text-xs font-semibold text-warning-text"
								>
									{counts.forMe}
								</span>
							) : null}
						</Link>
					))}
				</div>
			))}
			<a
				href="/"
				className="mt-4 rounded-md px-3 py-2 text-sm font-medium text-foreground hover:bg-muted md:hidden"
			>
				Back to the app
			</a>
			<p className="mt-4 px-3 text-xs text-muted-foreground">
				Admin app built {formatDateTime(__BUILT_AT__)}
			</p>
		</nav>
	);

	return (
		<div className="min-h-screen">
			<header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-border bg-background px-3 md:px-5">
				<Button
					variant="ghost"
					className="md:hidden"
					aria-label="Menu"
					aria-expanded={open}
					onClick={() => setOpen(!open)}
				>
					☰
				</Button>
				<span
					aria-hidden="true"
					className="hidden h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary text-sm font-bold text-primary-foreground sm:inline-flex"
				>
					P
				</span>
				<div className="min-w-0 flex-1">
					<div className="truncate text-sm font-semibold">
						{me.data?.tenant_name ?? "…"}
					</div>
					<div className="truncate text-xs text-muted-foreground">
						ProcureOS Admin
					</div>
				</div>
				<DevSwitcher />
				<div className="hidden text-right text-xs sm:block">
					<div className="font-semibold">{me.data?.display_name}</div>
					<div className="text-muted-foreground">{me.data?.role}</div>
				</div>
				<AutomationControl />
				<a
					href="/"
					className="hidden min-h-9 items-center rounded-md border border-control bg-background px-3.5 text-sm font-medium shadow-xs hover:bg-muted md:inline-flex"
				>
					Back to the app
				</a>
				<ThemeButton />
				<Button variant="outline" onClick={signOut}>
					Sign out
				</Button>
			</header>
			<div className="flex">
				<aside className="sticky top-14 hidden h-[calc(100vh-3.5rem)] w-56 shrink-0 overflow-y-auto border-r border-border bg-background md:block">
					{nav}
				</aside>
				<div
					className={cn(
						"fixed inset-x-0 top-14 z-10 border-b border-border bg-background shadow-lg md:hidden",
						open ? "block" : "hidden",
					)}
				>
					{nav}
				</div>
				<main className="mx-auto w-full max-w-[1280px] min-w-0 flex-1 p-3 md:px-8 md:py-6">
					{me.isError ? (
						<p className="text-danger">Could not load your profile.</p>
					) : me.data === undefined ? (
						<p className="text-sm text-muted-foreground">Loading…</p>
					) : blocked ? (
						<NoAccess who={blocked[2]} role={me.data?.role} />
					) : (
						<>
							{BANNERS[me.data.company_state] ? (
								<p
									role="status"
									className="mb-3 rounded-md border border-warning bg-warning-soft px-3 py-2 text-sm text-warning-text"
								>
									{BANNERS[me.data.company_state]}
								</p>
							) : null}
							<Outlet />
						</>
					)}
				</main>
			</div>
		</div>
	);
}

export { can };
