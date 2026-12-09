import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader } from "../components/ui/card";
import { Field, Input } from "../components/ui/input";
import { NextStepTd, NextStepTh } from "../components/ui/next-step";
import { LoadState } from "../components/ui/state";
import { MoneyTd, MoneyTh, Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatInr } from "../lib/format";
import { day, today } from "./setup-buying";
import { RemoveButton, type Shared, select, useChange } from "./setup-shared";

type ApproverRole = {
	role: string;
	source: string;
	value: string | null;
	resolves_to: string;
	in_use: boolean;
};
type ApproversData = {
	roles: ApproverRole[];
	sources: string[];
	departments: { code: string; name: string; head_user: string | null }[];
	designations: string[];
	people: { code: string; name: string; designation: string | null }[];
};

const SOURCE_LABEL: Record<string, string> = {
	requester_manager: "The requester's own manager",
	department_head: "Head of the request's department",
	department_head_of: "Head of a named department",
	designation: "Whoever holds a designation",
	location_head: "Head of the request's delivery location",
};

export function Approvers(shared: Shared) {
	const data = useQuery({
		queryKey: ["setup-approvers"],
		queryFn: () => api<ApproversData>("/api/setup/approvers"),
	});
	const [form, setForm] = useState({
		role: "",
		source: "designation",
		value: "",
	});
	const [head, setHead] = useState({ code: "", person: "" });
	const save = useChange(shared, "setup-approvers", (reason) =>
		api(`/api/setup/approvers/${form.role}`, {
			method: "PUT",
			json: { source: form.source, value: form.value || null, reason },
		}),
	);
	const setHeadMutation = useChange(shared, "setup-approvers", (reason) =>
		api(`/api/setup/departments/${head.code}/head`, {
			method: "PUT",
			json: { person_code: head.person, reason },
		}),
	);
	const d = data.data;
	if (!d) return <LoadState failed={data.isError} what="The approvers" />;

	async function remove(role: string, reason: string) {
		await api(
			`/api/setup/approvers/${role}?reason=${encodeURIComponent(reason)}`,
			{ method: "DELETE" },
		);
		await data.refetch();
	}

	return (
		<>
			<Card className="mb-4">
				<CardHeader className="font-medium">
					Who fills each role in an approval chain
				</CardHeader>
				<Table>
					<thead>
						<tr>
							<Th>Role</Th>
							<Th>Found by</Th>
							<Th>Who that is now</Th>
							<Th>Used by a chain</Th>
							<NextStepTh />
						</tr>
					</thead>
					<tbody>
						{d.roles.map((r) => (
							<tr key={r.role}>
								<Td>
									<button
										type="button"
										className="underline"
										onClick={() =>
											setForm({
												role: r.role,
												source: r.source,
												value: r.value ?? "",
											})
										}
									>
										{r.role}
									</button>
								</Td>
								<Td>
									{SOURCE_LABEL[r.source] ?? r.source}
									{r.value ? `: ${r.value}` : ""}
								</Td>
								<Td>{r.resolves_to}</Td>
								<Td>{r.in_use ? "yes" : "no"}</Td>
								<NextStepTd>
									{r.in_use ? null : (
										<RemoveButton
											shared={shared}
											name={`Remove the approver role ${r.role}`}
											title={`Remove the approver role ${r.role}?`}
											body={`The role ${r.role} stops resolving to a person. It is not used in any approval chain now, so no approval is affected. This change applies immediately, is logged, and the director is emailed.`}
											onRemove={(why) => remove(r.role, why)}
										/>
									)}
								</NextStepTd>
							</tr>
						))}
					</tbody>
				</Table>
			</Card>
			<div className="grid gap-4 lg:grid-cols-2">
				<Card>
					<CardHeader className="font-medium">
						Add or change a role (click a role above to edit it)
					</CardHeader>
					<CardBody className="space-y-3">
						<Field label="Role name (lower case, for example procurement_head)">
							<Input
								value={form.role}
								onChange={(e) => setForm({ ...form, role: e.target.value })}
							/>
						</Field>
						<Field label="Found by">
							<select
								className={select}
								value={form.source}
								onChange={(e) => setForm({ ...form, source: e.target.value })}
							>
								{d.sources.map((s) => (
									<option key={s} value={s}>
										{SOURCE_LABEL[s] ?? s}
									</option>
								))}
							</select>
						</Field>
						{form.source === "department_head_of" ? (
							<Field label="Department">
								<select
									className={select}
									value={form.value}
									onChange={(e) => setForm({ ...form, value: e.target.value })}
								>
									<option value="">Choose</option>
									{d.departments.map((x) => (
										<option key={x.code} value={x.code}>
											{x.name} ({x.code})
										</option>
									))}
								</select>
							</Field>
						) : null}
						{form.source === "designation" ? (
							<Field label="Designation">
								<select
									className={select}
									value={form.value}
									onChange={(e) => setForm({ ...form, value: e.target.value })}
								>
									<option value="">Choose</option>
									{d.designations.map((x) => (
										<option key={x}>{x}</option>
									))}
								</select>
							</Field>
						) : null}
						<Button onClick={() => save.mutate()}>Save role</Button>
					</CardBody>
				</Card>
				<Card>
					<CardHeader className="font-medium">Head of a department</CardHeader>
					<CardBody className="space-y-3">
						<Field label="Department">
							<select
								className={select}
								value={head.code}
								onChange={(e) => setHead({ ...head, code: e.target.value })}
							>
								<option value="">Choose</option>
								{d.departments.map((x) => (
									<option key={x.code} value={x.code}>
										{x.name}: now {x.head_user ?? "nobody"}
									</option>
								))}
							</select>
						</Field>
						<Field label="New head">
							<select
								className={select}
								value={head.person}
								onChange={(e) => setHead({ ...head, person: e.target.value })}
							>
								<option value="">Choose</option>
								{d.people.map((p) => (
									<option key={p.code} value={p.code}>
										{p.name} ({p.designation})
									</option>
								))}
							</select>
						</Field>
						<Button onClick={() => setHeadMutation.mutate()}>Set head</Button>
					</CardBody>
				</Card>
			</div>
		</>
	);
}

// the stored top of the last band: it means "no limit"
const NO_LIMIT = 999999999;

type Rule = {
	id: number;
	rule_code: string;
	document: string;
	min_value: string;
	max_value: string;
	max_pct: string | null;
	category: string;
	department: string;
	location: string;
	spend_type: string;
	adds: boolean;
	chain: string[];
	version: number;
	effective_from: string;
	effective_to: string | null;
	in_force: boolean;
};
type RulesData = {
	rules: Rule[];
	problems: string[];
	roles: string[];
	documents: string[];
};

const DOC_WORDS: Record<string, string> = {
	request: "Purchase request",
	po: "Purchase order",
	invoice: "Invoice",
	non_po_invoice: "Bill without an order",
	po_amendment: "Order change",
	price_variance: "Price above the order",
	payment_run: "Payment run",
};
const SPEND_WORDS: Record<string, string> = {
	opex: "Running costs",
	capex: "Capital spend",
	ANY: "All spend",
};
const sentence = (code: string) => {
	const t = code.replace(/_/g, " ");
	return t.charAt(0).toUpperCase() + t.slice(1);
};
const docWords = (code: string) => DOC_WORDS[code] ?? sentence(code);
const everything = (v: string, all: string) => (v === "ANY" ? all : v);
const approverWords = (code: string) =>
	code === "auto" ? "Approves itself" : sentence(code);

export function ApprovalChains(shared: Shared) {
	const data = useQuery({
		queryKey: ["setup-chains"],
		queryFn: () => api<RulesData>("/api/setup/approval-rules"),
	});
	const [all, setAll] = useState(false);
	const [form, setForm] = useState({
		rule_code: "",
		document: "request",
		min_value: "",
		max_value: "",
		max_pct: "",
		spend_type: "opex",
		category_code: "ANY",
		department_code: "ANY",
		location_code: "ANY",
		effective_from: today(),
	});
	const [chain, setChain] = useState<string[]>([]);
	const [adds, setAdds] = useState(false);
	const [selfApproves, setSelfApproves] = useState(false);
	const [next, setNext] = useState("");
	const written = selfApproves ? "auto" : (adds ? "+" : "") + chain.join(">");
	const percentageBand =
		form.document === "price_variance" ||
		(form.document === "po_amendment" && selfApproves);
	const save = useChange(shared, "setup-chains", (reason) =>
		api("/api/setup/approval-rules", {
			method: "POST",
			json: {
				...form,
				rule_code: form.rule_code || null,
				max_pct: percentageBand ? form.max_pct || null : null,
				approver_chain: written,
				reason,
			},
		}),
	);
	const d = data.data;
	if (!d) return <LoadState failed={data.isError} what="The approval rules" />;
	const shown = d.rules.filter((r) => all || r.in_force);
	const edit = (r: Rule) => {
		setForm({
			rule_code: r.rule_code,
			document: r.document,
			min_value: r.min_value,
			max_value: r.max_value,
			max_pct: r.max_pct ?? "",
			spend_type: r.spend_type,
			category_code: r.category,
			department_code: r.department,
			location_code: r.location,
			effective_from: today(),
		});
		setAdds(r.adds);
		setSelfApproves(r.chain[0] === "auto");
		setChain(r.chain.filter((c) => c !== "auto"));
	};

	return (
		<>
			{d.problems.length ? (
				<Card className="mb-4 border-danger">
					<CardBody className="space-y-1 text-sm text-danger">
						<strong>The rule table has a problem:</strong>
						{d.problems.map((p) => (
							<div key={p}>{p}</div>
						))}
					</CardBody>
				</Card>
			) : null}
			<Card className="mb-4">
				<CardHeader className="flex items-center justify-between font-medium">
					<span>Who approves what</span>
					<label className="flex items-center gap-2 text-sm font-normal">
						<input
							type="checkbox"
							checked={all}
							onChange={(e) => setAll(e.target.checked)}
						/>
						show earlier versions
					</label>
				</CardHeader>
				<Table>
					<thead>
						<tr>
							<Th>Rule</Th>
							<Th>For</Th>
							<MoneyTh>Value from</MoneyTh>
							<MoneyTh>Value up to</MoneyTh>
							<Th>Approved by, in order</Th>
							<Th>Version</Th>
							<Th>From – to</Th>
						</tr>
					</thead>
					<tbody>
						{shown.map((r) => (
							<tr key={r.id}>
								<Td className="whitespace-nowrap">
									<button
										type="button"
										className="cursor-pointer text-primary underline"
										onClick={() => edit(r)}
									>
										{r.rule_code}
									</button>
								</Td>
								<Td>
									{docWords(r.document)}
									<div className="text-xs text-muted-foreground">
										{SPEND_WORDS[r.spend_type] ?? sentence(r.spend_type)} ·{" "}
										{everything(r.category, "all categories")} ·{" "}
										{everything(r.department, "all departments")} ·{" "}
										{everything(r.location, "all locations")}
									</div>
								</Td>
								<MoneyTd label="Value from" value={r.min_value} />
								<MoneyTd label="Value up to">
									{Number(r.max_value) >= NO_LIMIT
										? "No limit"
										: formatInr(r.max_value)}
									{r.max_pct !== null ? (
										<div className="text-xs text-muted-foreground">
											and up to {Number(r.max_pct)}%
										</div>
									) : null}
								</MoneyTd>
								<Td>
									{r.adds ? "adds " : ""}
									{r.chain.join(" → ")}
									{r.chain[0] === "auto" ? " (approves itself)" : ""}
								</Td>
								<Td>
									v{r.version}{" "}
									{r.in_force ? <Badge tone="success">in force</Badge> : null}
								</Td>
								<Td className="whitespace-nowrap">
									{day(r.effective_from)} – {day(r.effective_to)}
								</Td>
							</tr>
						))}
					</tbody>
				</Table>
			</Card>
			<Card>
				<CardHeader className="font-medium">
					Change who approves (click a rule above to start from it). The change
					is a new version that starts on the date below; decisions already made
					keep the version they used.
				</CardHeader>
				<CardBody className="grid gap-3 md:grid-cols-4">
					<Field label="Rule (empty for a new one)">
						<Input
							value={form.rule_code}
							onChange={(e) => setForm({ ...form, rule_code: e.target.value })}
						/>
					</Field>
					<Field label="Document">
						<select
							className={select}
							value={form.document}
							onChange={(e) => setForm({ ...form, document: e.target.value })}
						>
							{d.documents.map((x) => (
								<option key={x} value={x}>
									{docWords(x)}
								</option>
							))}
						</select>
					</Field>
					<Field label="Value from (₹)">
						<Input
							inputMode="decimal"
							value={form.min_value}
							onChange={(e) => setForm({ ...form, min_value: e.target.value })}
						/>
					</Field>
					<Field label="Value up to (₹)">
						<Input
							inputMode="decimal"
							value={form.max_value}
							onChange={(e) => setForm({ ...form, max_value: e.target.value })}
						/>
					</Field>
					{percentageBand ? (
						<Field label="Percentage cap (%)">
							<Input
								inputMode="decimal"
								value={form.max_pct}
								onChange={(e) => setForm({ ...form, max_pct: e.target.value })}
							/>
						</Field>
					) : null}
					<Field label="Spend type">
						<select
							className={select}
							value={form.spend_type}
							onChange={(e) => setForm({ ...form, spend_type: e.target.value })}
						>
							{["opex", "capex", "ANY"].map((x) => (
								<option key={x} value={x}>
									{SPEND_WORDS[x]}
								</option>
							))}
						</select>
					</Field>
					<Field label="Location (empty for every location)">
						<Input
							value={form.location_code === "ANY" ? "" : form.location_code}
							onChange={(e) =>
								setForm({ ...form, location_code: e.target.value || "ANY" })
							}
						/>
					</Field>
					<fieldset className="space-y-2 md:col-span-2">
						<legend className="text-sm font-medium">
							Approved by, in order
						</legend>
						<label className="flex items-center gap-2 text-sm">
							<input
								type="checkbox"
								checked={selfApproves}
								onChange={(e) => setSelfApproves(e.target.checked)}
							/>
							Approves itself (nobody needs to approve)
						</label>
						{selfApproves ? null : (
							<>
								<ol className="list-decimal space-y-1 pl-5 text-sm">
									{chain.map((c, i) => (
										<li key={c}>
											<span className="mr-2">{approverWords(c)}</span>
											<Button
												variant="outline"
												className="mr-1 min-h-8 px-2 py-0.5 text-xs"
												disabled={i === 0}
												aria-label={`Move ${approverWords(c)} earlier`}
												onClick={() =>
													setChain(
														chain.map((x, j) =>
															j === i - 1 ? c : j === i ? chain[i - 1] : x,
														),
													)
												}
											>
												Earlier
											</Button>
											<Button
												variant="outline"
												className="min-h-8 px-2 py-0.5 text-xs"
												aria-label={`Remove ${approverWords(c)} from the chain`}
												onClick={() => setChain(chain.filter((x) => x !== c))}
											>
												Remove
											</Button>
										</li>
									))}
								</ol>
								<div className="flex gap-2">
									<select
										className={select}
										aria-label="Add an approver"
										value={next}
										onChange={(e) => setNext(e.target.value)}
									>
										<option value="">Add an approver</option>
										{d.roles
											.filter((x) => !chain.includes(x))
											.map((x) => (
												<option key={x} value={x}>
													{approverWords(x)}
												</option>
											))}
									</select>
									<Button
										variant="outline"
										disabled={!next}
										onClick={() => {
											setChain([...chain, next]);
											setNext("");
										}}
									>
										Add
									</Button>
								</div>
								<label className="flex items-center gap-2 text-sm">
									<input
										type="checkbox"
										checked={adds}
										onChange={(e) => setAdds(e.target.checked)}
									/>
									Add these to the approvers chosen by value (instead of
									replacing them)
								</label>
							</>
						)}
					</fieldset>
					<Field label="Starts on">
						<Input
							type="date"
							value={form.effective_from}
							onChange={(e) =>
								setForm({ ...form, effective_from: e.target.value })
							}
						/>
					</Field>
					<div className="flex items-end">
						<Button onClick={() => save.mutate()}>Save new version</Button>
					</div>
				</CardBody>
			</Card>
		</>
	);
}
