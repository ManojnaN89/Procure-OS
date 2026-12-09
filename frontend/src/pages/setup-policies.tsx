import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { Actor } from "../components/ui/autopilot-star";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader } from "../components/ui/card";
import { Field, Input, Textarea } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { Empty, LoadState } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { actorName, plainWords, valueText } from "../lib/words";
import { day, RuleFrame, StartsOn, today, type Version } from "./setup-buying";
import { type Shared, select, useChange } from "./setup-shared";

type LastChange = { at: string; by: string; reason: string } | null;
type PolicyRow = {
	key: string;
	label: string;
	help: string;
	kind: string;
	default: string;
	value: string;
	set: boolean;
	min: number | null;
	max: number | null;
	choices: string[];
	last_change: LastChange;
};
type ToleranceRow = {
	key: string;
	label: string;
	default?: string | null;
	values: { category: string; value: string; last_change: LastChange }[];
};
type ToleranceVersion = Version & {
	values: { key: string; category: string; value: string }[];
};
type PoliciesData = {
	settings: PolicyRow[];
	tolerances: ToleranceRow[];
	categories: string[];
	in_force: number;
	versions: ToleranceVersion[];
};

function since(c: LastChange): string {
	return c ? `Last changed ${c.at.slice(0, 10)}: ${c.reason}` : "Never changed";
}

// The settings grouped by topic, so the one long table reads in sections. A key no topic names lands under
// "Everything else", so a setting added later is never lost.
const TOPICS: [string, RegExp][] = [
	[
		"Approvals and budgets",
		/^(budget_|approval_|auto_approve|demand_change_case_days)/,
	],
	[
		"Quotations and suppliers",
		/^(rfq_|min_quotes_|default_rfq|identity_check|prospect_|public_mail|bank_verification|score_weight|low_price)/,
	],
	[
		"Orders and delivery",
		/^(po_terms|po_send|price_band|supplier_ack|supplier_date|delivery_)/,
	],
	["Payments and tax", /^(payment_run_|tds_|rtgs_|msme_)/],
	[
		"Stock and planning",
		/^(combine_|auto_replenish|receiving_buffer|stock_freshness|late_supply|case_due|auto_store|store_check|inventory_owner|count_auto)/,
	],
	["Mail and AI", /(_mailbox$|mail_authserv|^ai_)/],
];

function topicOf(key: string): string {
	return TOPICS.find(([, re]) => re.test(key))?.[0] ?? "Everything else";
}

export function Policies(shared: Shared) {
	const data = useQuery({
		queryKey: ["setup-policies"],
		queryFn: () => api<PoliciesData>("/api/setup/policies"),
	});
	const [edits, setEdits] = useState<Record<string, string>>({});
	const [query, setQuery] = useState("");
	const [saving, setSaving] = useState("");
	const [tol, setTol] = useState({
		key: "price_pct",
		category: "ANY",
		value: "",
	});
	const [from, setFrom] = useState(today());
	const save = useChange(shared, "setup-policies", (reason) =>
		api(`/api/setup/tolerances/${tol.key}`, {
			method: "PUT",
			json: {
				category: tol.category,
				value: tol.value,
				effective_from: from,
				reason,
			},
		}),
	);
	const d = data.data;
	if (!d) return <LoadState failed={data.isError} what="The policies" />;
	const inForce = d.versions.find((v) => v.version === d.in_force);

	// the search box filters the rows by their words; with no text every setting shows, in its topic
	const q = query.trim().toLowerCase();
	const byTopic = new Map<string, PolicyRow[]>();
	for (const p of d.settings) {
		if (q && !`${p.label} ${p.help} ${p.key}`.toLowerCase().includes(q))
			continue;
		const t = topicOf(p.key);
		const rows = byTopic.get(t);
		if (rows) rows.push(p);
		else byTopic.set(t, [p]);
	}
	const topics = [...TOPICS.map(([t]) => t), "Everything else"].filter(
		(t) => (byTopic.get(t)?.length ?? 0) > 0,
	);
	const shown = [...byTopic.values()].flat().length;

	async function saveSetting(key: string) {
		if (!shared.reason.trim()) {
			shared.fail("Write the reason for the change at the top first.");
			return;
		}
		setSaving(key);
		try {
			await api(`/api/setup/policies/${key}`, {
				method: "PUT",
				json: { value: edits[key], reason: shared.reason.trim() },
			});
			shared.fail("");
			setEdits({ ...edits, [key]: undefined as unknown as string });
			await data.refetch();
		} catch (e) {
			shared.fail((e as Error).message);
		} finally {
			setSaving("");
		}
	}

	const row = (p: PolicyRow) => {
		const value = edits[p.key] ?? p.value;
		return (
			<tr key={p.key}>
				<Td>
					{plainWords(p.label)}
					{p.help ? (
						<div className="text-xs text-muted-foreground">
							{plainWords(p.help)}
						</div>
					) : null}
				</Td>
				<Td className={p.kind === "text" ? "w-[28rem]" : "w-56"}>
					{p.kind === "bool" || p.kind === "choice" ? (
						<select
							className={select}
							aria-label={p.label}
							value={value}
							onChange={(e) => setEdits({ ...edits, [p.key]: e.target.value })}
						>
							{p.kind === "bool" ? (
								<>
									<option value="true">Yes</option>
									<option value="false">No</option>
								</>
							) : (
								p.choices.map((c) => <option key={c}>{c}</option>)
							)}
						</select>
					) : p.kind === "text" ? (
						<Textarea
							aria-label={p.label}
							rows={12}
							value={value}
							onChange={(e) => setEdits({ ...edits, [p.key]: e.target.value })}
						/>
					) : (
						<Input
							aria-label={p.label}
							inputMode={
								p.kind === "email"
									? "email"
									: p.kind === "host"
										? "url"
										: "decimal"
							}
							placeholder={
								p.kind === "email" || p.kind === "host" ? "none" : undefined
							}
							value={value}
							onChange={(e) => setEdits({ ...edits, [p.key]: e.target.value })}
						/>
					)}
					<div className="text-xs text-muted-foreground">
						{p.set ? "" : "default · "}
						{p.min !== null ? `from ${p.min}` : ""}
						{p.max !== null ? ` to ${p.max}` : ""}
					</div>
				</Td>
				<Td className="text-xs text-muted-foreground">
					{since(p.last_change)}
				</Td>
				<NextStepTd>
					<NextStep
						disabled={
							saving === p.key ||
							edits[p.key] === undefined ||
							value === p.value
						}
						onClick={() => saveSetting(p.key)}
					>
						Save
					</NextStep>
				</NextStepTd>
			</tr>
		);
	};

	return (
		<>
			<div className="mb-4 max-w-sm">
				<Field label="Search policies">
					<Input
						type="search"
						value={query}
						onChange={(e) => setQuery(e.target.value)}
						placeholder="For example: mailbox, reminder, tax at source"
					/>
				</Field>
				{q ? (
					<p className="mt-1 text-xs text-muted-foreground">
						{shown} of {d.settings.length} settings
					</p>
				) : null}
			</div>
			{q && shown === 0 ? (
				<Card className="mb-4">
					<CardBody>
						No policies match this search. Clear it to see all settings.
					</CardBody>
				</Card>
			) : null}
			{topics.map((t) => (
				<Card key={t} className="mb-4">
					<CardHeader className="font-medium">
						{t} ({byTopic.get(t)?.length ?? 0})
					</CardHeader>
					<Table>
						<thead>
							<tr>
								<Th>Policy</Th>
								<Th>Value</Th>
								<Th>Last changed</Th>
								<NextStepTh />
							</tr>
						</thead>
						<tbody>{(byTopic.get(t) ?? []).map(row)}</tbody>
					</Table>
				</Card>
			))}
			<RuleFrame
				title="Tolerances"
				current={
					<>
						<p className="mb-2" data-testid="tolerance-in-force">
							Version in force: {d.in_force}
							{inForce ? ` (from ${day(inForce.effective_from)})` : ""}. By item
							category; "All categories" applies where a category has none of
							its own.
						</p>
						<Table>
							<thead>
								<tr>
									<Th>Tolerance</Th>
									<Th>Category: value</Th>
								</tr>
							</thead>
							<tbody>
								{d.tolerances.map((t) => (
									<tr key={t.key}>
										<Td>{t.label}</Td>
										<Td>
											{t.values.length
												? t.values.map((v) => (
														<button
															type="button"
															key={v.category}
															className="mr-3 underline"
															title={since(v.last_change)}
															onClick={() =>
																setTol({
																	key: t.key,
																	category: v.category,
																	value: v.value,
																})
															}
														>
															{v.category === "ANY"
																? "All categories"
																: v.category}
															: {v.value}
														</button>
													))
												: t.default != null
													? `${t.default}% (default)`
													: "not set"}
										</Td>
									</tr>
								))}
							</tbody>
						</Table>
					</>
				}
				versions={d.versions}
				history={(x) => {
					const row = x as ToleranceVersion;
					return (
						<div className="text-xs">
							{row.values.map((v) => (
								<div key={`${v.key}-${v.category}`}>
									{d.tolerances.find((t) => t.key === v.key)?.label ?? v.key} (
									{v.category}): {v.value}
								</div>
							))}
						</div>
					);
				}}
				form={
					<div className="grid gap-3 md:grid-cols-4">
						<Field label="Tolerance">
							<select
								className={select}
								value={tol.key}
								onChange={(e) => setTol({ ...tol, key: e.target.value })}
							>
								{d.tolerances.map((t) => (
									<option key={t.key} value={t.key}>
										{t.label}
									</option>
								))}
							</select>
						</Field>
						<Field label="Category">
							<select
								className={select}
								value={tol.category}
								onChange={(e) => setTol({ ...tol, category: e.target.value })}
							>
								{d.categories.map((c) => (
									<option key={c}>{c}</option>
								))}
							</select>
						</Field>
						<Field label="Value">
							<Input
								inputMode="decimal"
								value={tol.value}
								onChange={(e) => setTol({ ...tol, value: e.target.value })}
							/>
						</Field>
						<StartsOn value={from} onChange={setFrom} />
						<div className="flex items-end">
							<Button onClick={() => save.mutate()}>Save tolerance</Button>
						</div>
					</div>
				}
			/>
		</>
	);
}

type Change = {
	id: number;
	at: string;
	by_name: string | null;
	approved_by_name: string | null;
	area: string;
	key: string;
	old_value: unknown;
	new_value: unknown;
	reason: string;
};

// The areas a change is filed under, in words (the code stays in the row, under the key).
const AREAS: [string, string][] = [
	["person", "People added or switched on and off"],
	["role_grant", "Roles given"],
	["role_revoke", "Roles removed"],
	["limit", "Approval limits"],
	["manager", "Who reports to whom"],
	["role_permission", "What a role may do"],
	["approver_role", "Approver roles"],
	["department_head", "Heads of department"],
	["approval_rule", "Approval rules"],
	["buying_route_rule", "Buying route"],
	["supplier_selection_rule", "Supplier selection"],
	["touchless_rule", "Touchless orders"],
	["forward_buy_rule", "Forward buying"],
	["price_threshold_rule", "Price thresholds"],
	["non_po_rule", "Bills without an order"],
	["item_single_source", "Single-source items"],
	["policy", "Policies"],
	["tolerance", "Tolerances"],
	["automation", "Automation"],
	["company", "Company state"],
];
const areaName = (a: string) => AREAS.find(([code]) => code === a)?.[1] ?? a;

export function History() {
	const [area, setArea] = useState("");
	const [who, setWho] = useState("");
	const [text, setText] = useState("");
	const changes = useQuery({
		queryKey: ["setup-history", area],
		queryFn: () =>
			api<Change[]>(
				`/api/setup/changes?limit=200${area ? `&area=${encodeURIComponent(area)}` : ""}`,
			),
	});
	const all = changes.data;
	const people = [
		...new Set(
			(all ?? []).map((c) => actorName(c.by_name)).filter((n) => n !== "-"),
		),
	].sort();
	const needle = text.trim().toLowerCase();
	const rows = all?.filter(
		(c) =>
			(!who || actorName(c.by_name) === who) &&
			(!needle ||
				`${c.reason} ${c.key} ${areaName(c.area)} ${valueText(c.new_value)}`
					.toLowerCase()
					.includes(needle)),
	);
	const filtered = Boolean(area || who || needle);
	return (
		<Card>
			<CardHeader className="font-medium">
				Every change, newest first
			</CardHeader>
			<CardBody className="grid gap-3 border-b border-border sm:grid-cols-3">
				<Field label="Area">
					<select
						className={select}
						value={area}
						onChange={(e) => setArea(e.target.value)}
					>
						<option value="">All areas</option>
						{AREAS.map(([code, name]) => (
							<option key={code} value={code}>
								{name}
							</option>
						))}
					</select>
				</Field>
				<Field label="Changed by">
					<select
						className={select}
						value={who}
						onChange={(e) => setWho(e.target.value)}
					>
						<option value="">Anyone</option>
						{people.map((n) => (
							<option key={n} value={n}>
								{n}
							</option>
						))}
					</select>
				</Field>
				<Field label="Find in reason or value">
					<Input value={text} onChange={(e) => setText(e.target.value)} />
				</Field>
			</CardBody>
			{!rows ? (
				<CardBody
					className={
						changes.isError
							? "text-sm text-danger-text"
							: "text-sm text-muted-foreground"
					}
				>
					{changes.isError
						? "The history could not load. Reload the page to try again."
						: "Loading the history…"}
				</CardBody>
			) : rows.length === 0 ? (
				<Empty>
					{filtered
						? "No change matches these filters. Clear a filter to see more."
						: "No change has been made in the setup yet. Every change made on these tabs, with its reason, will be listed here. Changes made before go-live, or while the company was loaded, are not in this list; "}
					{filtered ? null : (
						<Link to="/audit" className="text-primary underline">
							the Audit page
						</Link>
					)}
					{filtered ? null : " lists every action, including those."}
				</Empty>
			) : (
				<>
					<p className="px-5 pt-3 text-sm" role="status">
						{`${rows.length} ${rows.length === 1 ? "change" : "changes"}`}
						{filtered ? " match" : " in all"}; the latest was on{" "}
						{formatDateTime(rows[0].at)}.
					</p>
					<Table stack>
						<thead>
							<tr>
								<Th>When</Th>
								<Th>Who</Th>
								<Th>Approved by</Th>
								<Th>What</Th>
								<Th>Was</Th>
								<Th>Now</Th>
								<Th>Why</Th>
							</tr>
						</thead>
						<tbody>
							{rows.map((c) => (
								<tr key={c.id}>
									<Td label="When" className="whitespace-nowrap">
										{formatDateTime(c.at)}
									</Td>
									<Td label="Who">
										<Actor by={c.by_name} />
									</Td>
									<Td label="Approved by">
										<Actor by={c.approved_by_name} />
									</Td>
									<Td label="What">
										{areaName(c.area)}
										<div className="text-xs text-muted-foreground">
											{c.area} · {c.key}
										</div>
									</Td>
									<Td label="Was">{valueText(plainValue(c.old_value))}</Td>
									<Td label="Now">{valueText(plainValue(c.new_value))}</Td>
									<Td label="Why">{plainWords(c.reason)}</Td>
								</tr>
							))}
						</tbody>
					</Table>
				</>
			)}
		</Card>
	);
}

/** A stored change often wraps one value as {"value": 5}; show the value itself. */
function plainValue(v: unknown): unknown {
	if (v && typeof v === "object" && !Array.isArray(v)) {
		const entries = Object.entries(v as Record<string, unknown>);
		if (entries.length === 1) return entries[0][1];
	}
	return v;
}
