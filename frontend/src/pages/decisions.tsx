import { useQuery } from "@tanstack/react-query";
import { Fragment, useMemo, useState } from "react";
import { Details } from "../components/details";
import { Actor } from "../components/ui/autopilot-star";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardBody, PageTitle } from "../components/ui/card";
import { Field, Input } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { Empty, ListStatus } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { label } from "../lib/words";
import { select } from "./setup-shared";

type Evaluation = {
	id: number;
	at: string;
	key: string;
	version: number;
	input: Record<string, unknown> | null;
	output: Record<string, unknown> | null;
	actor: string;
	case_ref: string | null;
};

const TABLES: Record<string, string> = {
	price_threshold: "Price review",
	forward_buy: "Forward buying",
	approval: "Approval",
	buying_route: "Buying route",
	supplier_selection: "Supplier selection",
	touchless: "Touchless order",
};
const tableName = (key: string) => TABLES[key] ?? label(key);

const REASONS: Record<string, string> = {
	on_contract: "the item is on contract",
};

type Verdict = { text: string; acted: boolean | null };

/** One line: what was decided about what, and the outcome, in words. */
function verdict(e: Evaluation): Verdict {
	const input = e.input ?? {};
	const out = e.output ?? {};
	const subject = String(input.item ?? e.case_ref ?? "");
	const name = tableName(e.key);
	const head = subject ? `${name} ${subject}` : name;
	if (typeof out.goes_ahead === "boolean") {
		const why = typeof out.why === "string" ? out.why : "";
		const spoken = why.replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (w) =>
			w.replaceAll("_", " "),
		);
		const sentence = spoken.charAt(0).toUpperCase() + spoken.slice(1);
		return {
			text: out.goes_ahead
				? `${head}: a claim goes ahead. ${sentence}`.trim()
				: `${head}: no action. ${sentence}`.trim(),
			acted: out.goes_ahead,
		};
	}
	if (typeof out.recommended === "boolean") {
		const reason = String(out.reason ?? "");
		const because = REASONS[reason] ?? label(reason).toLowerCase();
		return {
			text: out.recommended
				? `${head}: buying ahead is recommended`
				: `${head}: no forward buy, ${because}`,
			acted: out.recommended,
		};
	}
	return { text: `${head}: decided by version ${e.version}`, acted: null };
}

function Why({ e }: { e: Evaluation }) {
	const { data, isError } = useQuery({
		queryKey: ["rule-evaluation", e.id],
		queryFn: () =>
			api<{ trace: unknown }>(`/api/admin/rule-evaluations/${e.id}`),
	});
	return (
		<div className="grid gap-4 py-2 md:grid-cols-3">
			<section aria-label="What went in">
				<h3 className="mb-1 text-sm font-semibold">What went in</h3>
				<Details data={e.input} />
			</section>
			<section aria-label="What came out">
				<h3 className="mb-1 text-sm font-semibold">What came out</h3>
				<Details data={e.output} />
			</section>
			<section aria-label="How the rule got there">
				<h3 className="mb-1 text-sm font-semibold">How the rule got there</h3>
				{isError ? (
					<p role="alert" className="text-sm text-danger-text">
						The steps could not load.
					</p>
				) : data ? (
					<Details data={data.trace} />
				) : (
					<p className="text-sm text-muted-foreground">Loading…</p>
				)}
			</section>
		</div>
	);
}

/** The date of a stored moment in India, as YYYY-MM-DD, to compare with the date filters. */
const indiaDay = (iso: string) =>
	new Date(iso).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

export function DecisionsPage() {
	const [table, setTable] = useState("");
	const [caseText, setCaseText] = useState("");
	const [from, setFrom] = useState("");
	const [to, setTo] = useState("");
	const [open, setOpen] = useState<number | null>(null);
	const [limit, setLimit] = useState(25);
	const { data, isLoading, isError } = useQuery({
		queryKey: ["rule-evaluations"],
		queryFn: () => api<Evaluation[]>("/api/admin/rule-evaluations?limit=500"),
	});

	const tables = useMemo(
		() => [...new Set((data ?? []).map((e) => e.key))].sort(),
		[data],
	);
	const rows = useMemo(() => {
		const needle = caseText.trim().toLowerCase();
		return (data ?? []).filter((e) => {
			if (table && e.key !== table) return false;
			const day = indiaDay(e.at);
			if (from && day < from) return false;
			if (to && day > to) return false;
			if (!needle) return true;
			return `${e.case_ref ?? ""} ${verdict(e).text}`
				.toLowerCase()
				.includes(needle);
		});
	}, [data, table, caseText, from, to]);
	const acted = rows.filter((e) => verdict(e).acted === true).length;
	const filtered = Boolean(table || caseText || from || to);

	return (
		<>
			<PageTitle sub="Each time a rule table decided something: the outcome first, and on request what went in, what came out and which version decided it.">
				Rule decisions
			</PageTitle>
			{data ? (
				<p className="mb-3 text-sm" role="status">
					{rows.length === 0
						? filtered
							? "No decision matches these filters."
							: "No decision has been recorded yet."
						: `${rows.length} ${rows.length === 1 ? "decision" : "decisions"} shown${filtered ? " for these filters" : ""}: ${acted} led to action, ${rows.length - acted} did not.`}
				</p>
			) : null}
			<Card className="mb-4">
				<CardBody className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
					<Field label="Rule table">
						<select
							className={select}
							value={table}
							onChange={(e) => setTable(e.target.value)}
						>
							<option value="">All rule tables</option>
							{tables.map((k) => (
								<option key={k} value={k}>
									{tableName(k)}
								</option>
							))}
						</select>
					</Field>
					<Field label="Case or item">
						<Input
							value={caseText}
							onChange={(e) => setCaseText(e.target.value)}
							placeholder="For example RM-05 or CNT-0001"
						/>
					</Field>
					<Field label="From date">
						<Input
							type="date"
							value={from}
							onChange={(e) => setFrom(e.target.value)}
						/>
					</Field>
					<Field label="To date">
						<Input
							type="date"
							value={to}
							onChange={(e) => setTo(e.target.value)}
						/>
					</Field>
				</CardBody>
			</Card>
			<Card>
				<ListStatus loading={isLoading} failed={isError} />
				{rows.length > 0 ? (
					<Table stack>
						<thead>
							<tr>
								<Th>Decision</Th>
								<Th>Rule table</Th>
								<Th>When</Th>
								<Th>Asked by</Th>
								<NextStepTh />
							</tr>
						</thead>
						<tbody>
							{rows.slice(0, limit).map((e) => {
								const v = verdict(e);
								return (
									<Fragment key={e.id}>
										<tr>
											<Td>
												<span className="font-medium">{v.text}</span>
												{e.case_ref ? (
													<div className="text-xs text-muted-foreground">
														Case {e.case_ref}
													</div>
												) : null}
											</Td>
											<Td label="Rule table" className="whitespace-nowrap">
												{tableName(e.key)}{" "}
												<Badge tone="info">{`v${e.version}`}</Badge>
											</Td>
											<Td label="When" className="whitespace-nowrap">
												{formatDateTime(e.at)}
											</Td>
											<Td label="Asked by">
												<Actor by={e.actor} />
											</Td>
											<NextStepTd>
												<NextStep
													aria-expanded={open === e.id}
													onClick={() => setOpen(open === e.id ? null : e.id)}
												>
													{open === e.id ? "Hide" : "View"}
												</NextStep>
											</NextStepTd>
										</tr>
										{open === e.id ? (
											<tr>
												<Td colSpan={5}>
													<Why e={e} />
												</Td>
											</tr>
										) : null}
									</Fragment>
								);
							})}
						</tbody>
					</Table>
				) : null}
				{rows.length > limit ? (
					<div className="px-5 py-3">
						<Button variant="outline" onClick={() => setLimit(limit + 25)}>
							{`Show 25 more (${rows.length - limit} not shown)`}
						</Button>
					</div>
				) : null}
				{data && rows.length === 0 ? (
					<Empty>
						{filtered
							? "Change or clear the filters to see more."
							: "Decisions appear here when a rule table is used, for example when a price is reviewed or an approval rule is picked."}
					</Empty>
				) : null}
			</Card>
		</>
	);
}
