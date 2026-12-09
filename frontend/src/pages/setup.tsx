import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader, PageTitle } from "../components/ui/card";
import { ConfirmDialog } from "../components/ui/dialog";
import { Field, Input } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { LoadState } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { TabPanel, Tabs } from "../components/ui/tabs";
import { api } from "../lib/api";
import { formatInr } from "../lib/format";
import { can, useMe } from "../lib/me";
import { ApprovalChains, Approvers } from "./setup-approvals";
import {
	BuyingRoute,
	ForwardBuying,
	NonPoRules,
	PriceThresholds,
	SingleSource,
	SupplierSelection,
	Touchless,
} from "./setup-buying";
import { GoLive } from "./setup-golive";
import { History, Policies } from "./setup-policies";
import { type Shared, select, useChange } from "./setup-shared";

type Person = {
	user_id: number;
	name: string;
	email: string | null;
	active: boolean;
	roles: { id: number; role: string; location: string | null }[];
	limits: { id: number; document: string; max_value: string }[];
	person: {
		code: string;
		name: string;
		designation: string | null;
		manager_code: string | null;
	} | null;
};
type People = {
	people: Person[];
	roles: string[];
	org: { code: string; name: string; designation: string | null }[];
	documents: string[];
};
type RoleRow = { role: string; permissions: string[] };
type Roles = {
	roles: RoleRow[];
	permissions: { action: string; label: string; admin_only: boolean }[];
};

// The fourteen tabs, in four groups so the page reads as four jobs. The tabs keep one order (People first, the
// buying rules together, History before Go-live); the group titles are labels, not tabs themselves.
const TAB_GROUPS: {
	title: string;
	tabs: { id: string; label: string; need: string[] }[];
}[] = [
	{
		title: "People and roles",
		tabs: [
			{ id: "people", label: "People", need: ["admin.users"] },
			{ id: "roles", label: "Roles", need: ["admin.users"] },
		],
	},
	{
		title: "Approval and buying rules",
		tabs: [
			{ id: "approvers", label: "Approvers", need: ["admin.rules"] },
			{ id: "chains", label: "Approval rules", need: ["admin.rules"] },
			{ id: "route", label: "Buying route", need: ["admin.rules"] },
			{ id: "selection", label: "Supplier selection", need: ["admin.rules"] },
			{ id: "touchless", label: "Touchless orders", need: ["admin.rules"] },
			{ id: "forward-buy", label: "Forward buying", need: ["admin.rules"] },
			{ id: "thresholds", label: "Price thresholds", need: ["admin.rules"] },
			{ id: "non-po", label: "Bills without an order", need: ["admin.rules"] },
			{ id: "single", label: "Single-source items", need: ["admin.rules"] },
		],
	},
	{
		title: "Policies",
		tabs: [{ id: "policies", label: "Policies", need: ["admin.settings"] }],
	},
	{
		title: "History",
		tabs: [
			{
				id: "history",
				label: "History",
				need: ["audit.view", "admin.settings"],
			},
			{
				id: "golive",
				label: "Go-live",
				need: ["admin.users", "admin.rules", "admin.settings", "audit.view"],
			},
		],
	},
];

// What each section is for, said once above it, so the page makes its point before the controls.
const ABOUT: Record<string, string> = {
	people: "Who works here, which roles they hold and what they may approve.",
	roles: "What each role is allowed to do. One role at a time.",
	approvers: "Which roles and heads of department approve requests.",
	chains: "Who approves a request, by its value, kind of spend and place.",
	route: "How each line is bought: contract, quotation, direct or emergency.",
	selection: "How the best quotation is picked and when a line is split.",
	touchless: "When an order may go out without a buyer touching it.",
	"forward-buy": "When to buy ahead of need to save on price.",
	thresholds: "How far above the market a price may be before it is queried.",
	"non-po": "Which bills may be paid without a purchase order.",
	single: "Items that may be bought from one supplier only.",
	policies: "The company's settings and tolerances.",
	history: "Every setup change, who made it and why.",
	golive: "What is ready and what still blocks going live.",
};
// Reading screens: nothing here changes, so they need no reason.
const READ_ONLY = ["history", "golive"];

export function SetupPage() {
	const me = useMe();
	const groups = TAB_GROUPS.map((g) => ({
		...g,
		tabs: g.tabs.filter((t) => can(me.data, ...t.need)),
	})).filter((g) => g.tabs.length > 0);
	const tabs = groups.flatMap((g) => g.tabs);
	const [tab, setTab] = useState("");
	const [reason, setReason] = useState("");
	const [error, setError] = useState("");
	const active = tab || tabs[0]?.id || "";
	const shared: Shared = {
		reason,
		fail: (message) => {
			setError(message);
			if (/reason/i.test(message) && message.startsWith("Write")) {
				const box = document.getElementById("change-reason");
				box?.scrollIntoView({ block: "center" });
				box?.focus();
			}
		},
	};

	return (
		<>
			<PageTitle sub="Who the people are and what they may do, who approves what, how things are bought, and the company's policies. Changes apply immediately, are logged with their reasons, and the director is emailed.">
				Company setup
			</PageTitle>
			{READ_ONLY.includes(active) ? null : (
				<div className="mb-4 rounded-lg border border-border bg-background px-4 py-2 shadow-xs">
					<Field label="Reason for the change you are about to make (needed for every change)">
						<Input
							id="change-reason"
							required
							value={reason}
							onChange={(e) => setReason(e.target.value)}
							placeholder="For example: new buyer joined, tolerance reviewed with finance"
						/>
					</Field>
				</div>
			)}
			{error ? (
				<p role="alert" className="mb-3 text-sm text-danger-text">
					{error}
				</p>
			) : null}
			{me.data && tabs.length === 0 ? (
				<p className="text-sm text-muted-foreground">
					You do not have access to the company setup. It is for the Admin.
				</p>
			) : null}
			<div className="grid items-start gap-6 lg:grid-cols-[200px_minmax(0,1fr)]">
				<nav
					aria-label="Setup sections"
					className="lg:sticky lg:top-[72px] lg:pr-1"
				>
					<select
						aria-label="Setup section"
						className={`${select} lg:hidden`}
						value={active}
						onChange={(e) => {
							setTab(e.target.value);
							setError("");
						}}
					>
						{groups.map((g) => (
							<optgroup key={g.title} label={g.title}>
								{g.tabs.map((t) => (
									<option key={t.id} value={t.id}>
										{t.label}
									</option>
								))}
							</optgroup>
						))}
					</select>
					<div className="hidden lg:block">
						<Tabs
							id="setup"
							groups={groups}
							active={active}
							vertical
							onChange={(t) => {
								setTab(t);
								setError("");
							}}
						/>
					</div>
				</nav>
				<TabPanel id="setup" tab={active} className="min-w-0">
					{ABOUT[active] ? (
						<p className="mb-3 text-sm text-muted-foreground">
							{groups.find((g) => g.tabs.some((t) => t.id === active))?.title}
							{" · "}
							{ABOUT[active]}
						</p>
					) : null}
					{active === "people" ? <PeopleTab {...shared} /> : null}
					{active === "roles" ? <RolesTab {...shared} /> : null}
					{active === "approvers" ? <Approvers {...shared} /> : null}
					{active === "chains" ? <ApprovalChains {...shared} /> : null}
					{active === "route" ? <BuyingRoute {...shared} /> : null}
					{active === "selection" ? <SupplierSelection {...shared} /> : null}
					{active === "touchless" ? <Touchless {...shared} /> : null}
					{active === "forward-buy" ? <ForwardBuying {...shared} /> : null}
					{active === "thresholds" ? <PriceThresholds {...shared} /> : null}
					{active === "non-po" ? <NonPoRules {...shared} /> : null}
					{active === "single" ? <SingleSource {...shared} /> : null}
					{active === "policies" ? <Policies {...shared} /> : null}
					{active === "history" ? <History /> : null}
					{active === "golive" ? <GoLive {...shared} /> : null}
				</TabPanel>
			</div>
		</>
	);
}

function PeopleTab(shared: Shared) {
	const data = useQuery({
		queryKey: ["setup-people"],
		queryFn: () => api<People>("/api/setup/people"),
	});
	const [add, setAdd] = useState({
		email: "",
		display_name: "",
		password: "",
		role: "Requester",
	});
	const [grant, setGrant] = useState({
		user_id: "",
		role: "Store",
		location: "",
	});
	const [limit, setLimit] = useState({
		user_id: "",
		document: "po",
		max_value: "",
	});
	const [manager, setManager] = useState({ user_id: "", manager_code: "" });
	const addPerson = useChange(shared, "setup-people", (reason) =>
		api("/api/setup/people", { method: "POST", json: { ...add, reason } }),
	);
	const giveRole = useChange(shared, "setup-people", (reason) =>
		api(`/api/setup/people/${grant.user_id}/roles`, {
			method: "POST",
			json: {
				role: grant.role,
				location: grant.location || null,
				reason,
			},
		}),
	);
	const setLimitMutation = useChange(shared, "setup-people", (reason) =>
		api(`/api/setup/people/${limit.user_id}/limits`, {
			method: "PUT",
			json: { ...limit, reason },
		}),
	);
	const setManagerMutation = useChange(shared, "setup-people", (reason) =>
		api(`/api/setup/people/${manager.user_id}/manager`, {
			method: "PUT",
			json: { manager_code: manager.manager_code || null, reason },
		}),
	);
	const people = data.data?.people ?? [];

	// A removal or a deactivation asks first: what goes, what happens next, and why.
	const [ask, setAsk] = useState<{
		title: string;
		body: string;
		label: string;
		run: (reason: string) => Promise<void>;
	} | null>(null);
	async function act(
		path: string,
		init: RequestInit & { json?: unknown },
		reason: string,
	) {
		const sep = path.includes("?") ? "&" : "?";
		const withReason = init.method === "DELETE";
		await api(
			withReason ? `${path}${sep}reason=${encodeURIComponent(reason)}` : path,
			init,
		);
		shared.fail("");
		await data.refetch();
	}
	const userSelect = (value: string, onChange: (v: string) => void) => (
		<select
			className={select}
			value={value}
			onChange={(e) => onChange(e.target.value)}
		>
			<option value="">Choose a person</option>
			{people.map((p) => (
				<option key={p.user_id} value={p.user_id}>
					{p.name}
				</option>
			))}
		</select>
	);

	if (!data.data) return <LoadState failed={data.isError} what="The people" />;

	return (
		<>
			<Card className="mb-4">
				<Table stack>
					<thead>
						<tr>
							<Th>Person</Th>
							<Th>Roles</Th>
							<Th>Approval limits</Th>
							<Th>Reports to</Th>
							<Th>Login</Th>
							<NextStepTh />
						</tr>
					</thead>
					<tbody>
						{people.map((p) => (
							<tr key={p.user_id}>
								<Td>
									{p.name}
									<div className="text-xs text-muted-foreground">{p.email}</div>
									{p.person ? (
										<div className="text-xs text-muted-foreground">
											{p.person.designation}
										</div>
									) : null}
								</Td>
								<Td label="Roles">
									{p.roles.map((r) => (
										<div key={r.id} className="flex items-center gap-2">
											<span>
												{r.role}
												{r.location ? ` (${r.location})` : ""}
											</span>
											<Button
												variant="outline"
												className="min-h-8 px-2 py-0.5 text-xs text-danger-text"
												aria-label={`Remove the ${r.role} role from ${p.name}`}
												onClick={() =>
													setAsk({
														title: `Remove the ${r.role} role from ${p.name}?`,
														body: `${p.name} can no longer do what ${r.role} allows${r.location ? ` at ${r.location}` : ""}, from their next page load. If this is their only role, they can sign in but do nothing. Work waiting for them in that role needs someone else. This change applies immediately, is logged, and the director is emailed.`,
														label: "Remove role",
														run: (why) =>
															act(
																`/api/setup/people/${p.user_id}/roles/${r.id}`,
																{ method: "DELETE" },
																why,
															),
													})
												}
											>
												Remove
											</Button>
										</div>
									))}
								</Td>
								<Td label="Approval limits">
									{p.limits.map((l) => (
										<div key={l.id} className="flex items-center gap-2">
											<span>{docName(l.document)}</span>
											<span className="ml-auto text-right whitespace-nowrap tabular-nums">
												{formatInr(l.max_value)}
											</span>
											<Button
												variant="outline"
												className="min-h-8 px-2 py-0.5 text-xs text-danger-text"
												aria-label={`Remove the ${docName(l.document)} limit of ${p.name}`}
												onClick={() =>
													setAsk({
														title: `Remove ${p.name}'s ${docName(l.document).toLowerCase()} limit?`,
														body: `${p.name} can no longer approve ${docName(l.document).toLowerCase()} up to ${formatInr(l.max_value)}. Anything above what is left of their limits needs another approver. This change applies immediately, is logged, and the director is emailed.`,
														label: "Remove limit",
														run: (why) =>
															act(
																`/api/setup/people/${p.user_id}/limits/${l.id}`,
																{ method: "DELETE" },
																why,
															),
													})
												}
											>
												Remove
											</Button>
										</div>
									))}
								</Td>
								<Td label="Reports to">
									{(data.data?.org ?? []).find(
										(o) => o.code === p.person?.manager_code,
									)?.name ??
										p.person?.manager_code ??
										"-"}
								</Td>
								<Td label="Login">
									<Badge tone={p.active ? "success" : "danger"}>
										{p.active ? "Active" : "Inactive"}
									</Badge>
								</Td>
								<NextStepTd>
									<div className="flex items-center justify-end gap-2">
										<NextStep
											aria-label={`${p.active ? "Deactivate" : "Activate"} ${p.name}`}
											onClick={() =>
												setAsk({
													title: p.active
														? `Deactivate ${p.name}?`
														: `Activate ${p.name}?`,
													body: p.active
														? `${p.name} can no longer sign in. Requests, orders or invoices waiting for them stay stuck until you name someone else, and an approval chain that has only them as approver stops working (the Go-live checks list such gaps). Their past work stays in the record.`
														: `${p.name} can sign in again with the roles they have.`,
													label: p.active ? "Deactivate" : "Activate",
													run: (why) =>
														act(
															`/api/setup/people/${p.user_id}/active`,
															{
																method: "POST",
																json: { active: !p.active, reason: why },
															},
															why,
														),
												})
											}
										>
											{p.active ? "Deactivate" : "Activate"}
										</NextStep>
									</div>
								</NextStepTd>
							</tr>
						))}
					</tbody>
				</Table>
			</Card>
			<Card className="mb-4">
				<CardHeader className="font-medium">Add a person</CardHeader>
				<CardBody className="grid max-w-3xl gap-3 md:grid-cols-2">
					<Field label="Email">
						<Input
							type="email"
							value={add.email}
							onChange={(e) => setAdd({ ...add, email: e.target.value })}
						/>
					</Field>
					<Field label="Name">
						<Input
							value={add.display_name}
							onChange={(e) => setAdd({ ...add, display_name: e.target.value })}
						/>
					</Field>
					<Field label="Password (at least 10 characters)">
						<Input
							type="password"
							autoComplete="new-password"
							value={add.password}
							onChange={(e) => setAdd({ ...add, password: e.target.value })}
						/>
					</Field>
					<Field label="Role">
						<select
							className={select}
							value={add.role}
							onChange={(e) => setAdd({ ...add, role: e.target.value })}
						>
							{(data.data?.roles ?? []).map((r) => (
								<option key={r}>{r}</option>
							))}
						</select>
					</Field>
					<div className="md:col-span-2">
						<Button
							disabled={addPerson.isPending}
							onClick={() => addPerson.mutate()}
						>
							Add person
						</Button>
					</div>
				</CardBody>
			</Card>
			<details className="mb-4">
				<summary className="cursor-pointer font-medium">
					More people actions
				</summary>
				<Card className="mb-3">
					<CardHeader className="font-medium">Give another role</CardHeader>
					<CardBody className="grid max-w-3xl gap-3 md:grid-cols-2">
						<Field label="Person">
							{userSelect(grant.user_id, (v) =>
								setGrant({ ...grant, user_id: v }),
							)}
						</Field>
						<Field label="Role">
							<select
								className={select}
								value={grant.role}
								onChange={(e) => setGrant({ ...grant, role: e.target.value })}
							>
								{(data.data?.roles ?? []).map((r) => (
									<option key={r}>{r}</option>
								))}
							</select>
						</Field>
						<Field label="Only at location (optional)">
							<Input
								value={grant.location}
								onChange={(e) =>
									setGrant({ ...grant, location: e.target.value })
								}
							/>
						</Field>
						<div className="md:col-span-2">
							<Button
								disabled={giveRole.isPending}
								onClick={() => giveRole.mutate()}
							>
								Give role
							</Button>
						</div>
					</CardBody>
				</Card>
				<Card className="mb-3">
					<CardHeader className="font-medium">Set an approval limit</CardHeader>
					<CardBody className="grid max-w-3xl gap-3 md:grid-cols-2">
						<Field label="Person">
							{userSelect(limit.user_id, (v) =>
								setLimit({ ...limit, user_id: v }),
							)}
						</Field>
						<Field label="Document">
							<select
								className={select}
								value={limit.document}
								onChange={(e) =>
									setLimit({ ...limit, document: e.target.value })
								}
							>
								{(data.data?.documents ?? []).map((d) => (
									<option key={d} value={d}>
										{docName(d)}
									</option>
								))}
							</select>
						</Field>
						<Field label="Up to (₹)">
							<Input
								inputMode="decimal"
								value={limit.max_value}
								onChange={(e) =>
									setLimit({ ...limit, max_value: e.target.value })
								}
							/>
						</Field>
						<div className="md:col-span-2">
							<Button
								disabled={setLimitMutation.isPending}
								onClick={() => setLimitMutation.mutate()}
							>
								Set limit
							</Button>
						</div>
					</CardBody>
				</Card>
				<Card className="mb-3">
					<CardHeader className="font-medium">Who they report to</CardHeader>
					<CardBody className="grid max-w-3xl gap-3 md:grid-cols-2">
						<Field label="Person">
							{userSelect(manager.user_id, (v) =>
								setManager({ ...manager, user_id: v }),
							)}
						</Field>
						<Field label="Manager">
							<select
								className={select}
								value={manager.manager_code}
								onChange={(e) =>
									setManager({ ...manager, manager_code: e.target.value })
								}
							>
								<option value="">Nobody</option>
								{(data.data?.org ?? []).map((o) => (
									<option key={o.code} value={o.code}>
										{o.name} ({o.designation})
									</option>
								))}
							</select>
						</Field>
						<div className="md:col-span-2">
							<Button
								disabled={setManagerMutation.isPending}
								onClick={() => setManagerMutation.mutate()}
							>
								Set manager
							</Button>
						</div>
					</CardBody>
				</Card>
			</details>
			{ask ? (
				<ConfirmDialog
					title={ask.title}
					body={<p>{ask.body}</p>}
					confirmLabel={ask.label}
					danger={ask.label !== "Activate"}
					reasonRequired
					initialReason={shared.reason}
					onClose={() => setAsk(null)}
					onConfirm={ask.run}
				/>
			) : null}
		</>
	);
}

// The documents an approval limit is set for, in words; a document added later shows its code.
const DOC_NAMES: Record<string, string> = {
	request: "Purchase requests",
	po: "Purchase orders",
	invoice: "Invoices",
	payment_run: "Payment runs",
};
const docName = (d: string) => DOC_NAMES[d] ?? d.replace(/_/g, " ");

const GROUPS: [string, string][] = [
	["request", "Requests"],
	["rfq", "Quotations"],
	["po", "Purchase orders"],
	["supplier", "Suppliers"],
	["grn", "Goods"],
	["stock", "Stock"],
	["replenishment", "Replenishment"],
	["invoice", "Invoices"],
	["payment", "Payments"],
	["budget", "Budgets"],
	["admin", "Setup"],
	["audit", "Audit"],
];

function RolesTab(shared: Shared) {
	const data = useQuery({
		queryKey: ["setup-roles"],
		queryFn: () => api<Roles>("/api/setup/roles"),
	});
	const [drafts, setDrafts] = useState<Record<string, string[]>>({});
	const [chosen, setChosen] = useState("");
	const [find, setFind] = useState("");
	const [saving, setSaving] = useState(false);
	if (!data.data) return <LoadState failed={data.isError} what="The roles" />;
	const perms = data.data.permissions;
	const roles = data.data.roles;
	const role =
		roles.find((r) => r.role === chosen) ??
		roles.find((r) => r.role === "Admin") ??
		roles[0];
	if (!role) return null;
	const isAdmin = role.role === "Admin";
	const current = drafts[role.role] ?? role.permissions;
	const changed = drafts[role.role] !== undefined;
	const q = find.trim().toLowerCase();

	async function saveRole() {
		if (!shared.reason.trim()) {
			shared.fail("Write the reason for the change at the top first.");
			return;
		}
		setSaving(true);
		try {
			await api(`/api/setup/roles/${role.role}`, {
				method: "PUT",
				json: { permissions: drafts[role.role], reason: shared.reason.trim() },
			});
			shared.fail("");
			const rest = { ...drafts };
			delete rest[role.role];
			setDrafts(rest);
			await data.refetch();
		} catch (e) {
			shared.fail((e as Error).message);
		} finally {
			setSaving(false);
		}
	}

	return (
		<div className="grid items-start gap-4 lg:grid-cols-[180px_minmax(0,1fr)]">
			<nav aria-label="Roles" className="flex flex-wrap gap-1 lg:flex-col">
				{roles.map((r) => {
					const on = r.role === role.role;
					return (
						<button
							key={r.role}
							type="button"
							aria-pressed={on}
							onClick={() => setChosen(r.role)}
							className={`min-h-9 cursor-pointer rounded-md px-3 py-1.5 text-left text-sm ${on ? "bg-primary/10 font-medium text-primary" : "border border-border bg-background hover:bg-muted"}`}
						>
							{r.role}
							{drafts[r.role] ? (
								<span className="ml-1 text-xs text-warning-text">
									(unsaved)
								</span>
							) : null}
						</button>
					);
				})}
			</nav>
			<Card>
				<CardHeader className="sticky top-14 z-10 flex flex-wrap items-center gap-3">
					<span className="font-medium">{role.role}</span>
					{isAdmin ? <Badge tone="info">setup role only</Badge> : null}
					<Input
						type="search"
						aria-label="Find a permission"
						placeholder="Find a permission"
						className="max-w-56 sm:ml-auto"
						value={find}
						onChange={(e) => setFind(e.target.value)}
					/>
					<Button disabled={!changed || saving} onClick={saveRole}>
						Save {role.role}
					</Button>
				</CardHeader>
				<CardBody className="space-y-2">
					{GROUPS.map(([prefix, label]) => {
						const items = perms.filter(
							(p) =>
								p.action.startsWith(prefix) &&
								(!q || p.label.toLowerCase().includes(q)),
						);
						if (!items.length) return null;
						const allowed = items.filter((p) =>
							current.includes(p.action),
						).length;
						return (
							<details
								key={prefix}
								open={q ? true : undefined}
								className="rounded-md border border-border"
							>
								<summary className="flex cursor-pointer items-center justify-between gap-2 px-3 py-2 text-sm font-medium">
									<span>{label}</span>
									<span className="text-xs font-normal text-muted-foreground">
										{allowed} of {items.length} allowed
									</span>
								</summary>
								<div className="border-t border-border px-3 py-2">
									{items.map((p) => {
										const blocked = isAdmin
											? !p.admin_only && !p.action.startsWith("audit.")
											: p.admin_only;
										const was = role.permissions.includes(p.action);
										const now = current.includes(p.action);
										return (
											<label
												key={p.action}
												className={`flex items-center gap-2 py-1 text-sm ${was !== now ? "font-medium text-warning-text" : ""}`}
											>
												<input
													type="checkbox"
													disabled={blocked}
													checked={now}
													onChange={(e) =>
														setDrafts({
															...drafts,
															[role.role]: e.target.checked
																? [...current, p.action]
																: current.filter((a) => a !== p.action),
														})
													}
												/>
												<span>{p.label}</span>
												{blocked ? (
													<span className="text-xs text-muted-foreground">
														{isAdmin
															? "(not held by the Admin role)"
															: "(held only by the Admin role)"}
													</span>
												) : null}
											</label>
										);
									})}
								</div>
							</details>
						);
					})}
				</CardBody>
			</Card>
		</div>
	);
}
