import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { Details } from "../components/details";
import { Actor } from "../components/ui/autopilot-star";
import { Badge } from "../components/ui/badge";
import { Card, CardBody, PageTitle } from "../components/ui/card";
import {
	NextStepLink,
	NextStepTd,
	NextStepTh,
} from "../components/ui/next-step";
import { Empty, ListStatus } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatDateTime, formatNumber } from "../lib/format";
import { actorName, label } from "../lib/words";

type Run = {
	id: number;
	thread_id: string;
	agent: string;
	capability: string | null;
	started_by: string | null;
	user_id: number | null;
	status: string;
	input: string | null;
	result: string | null;
	waiting_for: string | null;
	started_at: string;
	finished_at: string | null;
};

type RunCall = {
	id: number;
	step: string;
	provider: string | null;
	model: string | null;
	tokens_in: number;
	tokens_out: number;
	cost_usd: string;
	outcome: string;
	entity: string | null;
	entity_id: string | null;
};

type Step = {
	id: number;
	at: string;
	kind: string;
	name: string | null;
	detail: unknown;
};

const RUN_STATUS: Record<string, string> = {
	done: "Finished",
	waiting: "Waiting for a person",
	running: "Running",
	failed: "Failed",
};
const runStatus = (s: string) => RUN_STATUS[s] ?? label(s);
const toneOf = (s: string) =>
	s === "failed"
		? "danger"
		: s === "waiting"
			? "warning"
			: s === "done"
				? "success"
				: "info";

/** The tool or model step in words: "sourcing_note" becomes "Sourcing note". */
const stepName = (s: string | null) => (s ? label(s) : "-");

const OUTCOME: Record<string, string> = {
	ok: "Succeeded",
	error: "Failed",
	invalid: "Answer rejected",
	refusal: "Refused",
};
const outcomeText = (o: string) => OUTCOME[o] ?? label(o);
const PROVIDERS: Record<string, string> = { groq: "Groq" };
/** "openai/gpt-oss-20b" on groq, shown as "gpt-oss-20b (Groq)". */
const modelName = (provider: string | null, model: string | null) => {
	const name = (model ?? "").split("/").pop() || "-";
	return provider
		? `${name} (${PROVIDERS[provider] ?? label(provider)})`
		: name;
};

export function RunsPage() {
	const { data, isLoading, isError } = useQuery({
		queryKey: ["runs"],
		queryFn: () => api<Run[]>("/api/admin/agent-runs"),
	});
	return (
		<>
			<PageTitle sub="An agent run is one task an AI agent works through step by step, such as answering a question or looking into an invoice exception. Open a run to follow it from start to finish.">
				Agent runs
			</PageTitle>
			{data && data.length > 0 ? (
				<p className="mb-3 text-sm" role="status">
					{`${data.length} ${data.length === 1 ? "run" : "runs"}: ${data.filter((r) => r.status === "waiting").length} waiting for a person, ${data.filter((r) => r.status === "failed").length} failed.`}
				</p>
			) : null}
			<Card>
				<ListStatus loading={isLoading} failed={isError} />
				{data && data.length > 0 ? (
					<Table stack>
						<thead>
							<tr>
								<Th>Started</Th>
								<Th>Agent</Th>
								<Th>Started by</Th>
								<Th>Status</Th>
								<Th>Task</Th>
								<Th>Waiting for</Th>
								<NextStepTh />
							</tr>
						</thead>
						<tbody>
							{data?.map((r) => (
								<tr key={r.id}>
									<Td label="Started" className="whitespace-nowrap">
										{formatDateTime(r.started_at)}
									</Td>
									<Td label="Agent">
										{label(r.agent)}
										{r.capability ? (
											<div className="text-xs text-muted-foreground">
												{label(r.capability)}
											</div>
										) : null}
									</Td>
									<Td label="Started by">
										<Actor by={r.started_by} />
									</Td>
									<Td label="Status">
										<Badge tone={toneOf(r.status)}>{runStatus(r.status)}</Badge>
									</Td>
									<Td label="Task">{r.input}</Td>
									<Td label="Waiting for">{r.waiting_for}</Td>
									<NextStepTd>
										<NextStepLink
											to="/runs/$runId"
											params={{ runId: String(r.id) }}
										>
											View
										</NextStepLink>
									</NextStepTd>
								</tr>
							))}
						</tbody>
					</Table>
				) : null}
				{data?.length === 0 ? (
					<Empty>
						No agent runs yet. A run appears here when someone asks the
						assistant a question or an agent is started to work on a task, for
						example an invoice that does not match. Until then nothing has been
						asked of an agent.
					</Empty>
				) : null}
			</Card>
		</>
	);
}

export function RunDetailPage({ runId }: { runId: string }) {
	const { data, isLoading, isError } = useQuery({
		queryKey: ["run", runId],
		queryFn: () =>
			api<{ run: Run; steps: Step[]; model_calls?: RunCall[] }>(
				`/api/admin/agent-runs/${runId}`,
			),
	});
	return (
		<>
			<PageTitle sub={data ? `${data.run.agent} · ${data.run.thread_id}` : ""}>
				Run {runId}
			</PageTitle>
			<Link
				to="/runs"
				className="mb-4 inline-block text-sm text-primary underline"
			>
				Back to agent runs
			</Link>
			{data ? null : (
				<Card className="max-w-3xl">
					<ListStatus loading={isLoading} failed={isError} />
				</Card>
			)}
			{data ? (
				<div className="max-w-3xl space-y-3">
					<Card>
						<CardBody className="space-y-1 text-sm">
							<div>
								<Badge tone={toneOf(data.run.status)}>
									{runStatus(data.run.status)}
								</Badge>
							</div>
							<div className="text-xs text-muted-foreground">
								Area: {data.run.capability ? label(data.run.capability) : "-"} ·
								started by {actorName(data.run.started_by)}
							</div>
							<div>
								<span className="text-muted-foreground">Task: </span>
								{data.run.input}
							</div>
							{data.run.result ? (
								<div>
									<span className="text-muted-foreground">Result: </span>
									{data.run.result}
								</div>
							) : null}
						</CardBody>
					</Card>
					<h2 className="pt-2 text-base font-semibold">History</h2>
					<ol className="space-y-2">
						{data.steps.map((s, i) => (
							<li key={s.id}>
								<Card>
									<CardBody className="space-y-1">
										<div className="flex flex-wrap items-center gap-2 text-sm">
											<span className="text-muted-foreground">{i + 1}.</span>
											<Badge
												tone={
													s.kind === "error"
														? "danger"
														: s.kind === "wait"
															? "warning"
															: "info"
												}
											>
												{label(s.kind)}
											</Badge>
											<span className="font-medium">{stepName(s.name)}</span>
											<span className="text-xs text-muted-foreground">
												{formatDateTime(s.at)}
											</span>
										</div>
										<Details data={s.detail} />
									</CardBody>
								</Card>
							</li>
						))}
					</ol>
					{data.model_calls?.length ? (
						<Card>
							<CardBody className="space-y-1 text-sm">
								<div className="font-medium">Model calls of this run</div>
								{data.model_calls.map((c) => (
									<div key={c.id} className="text-xs">
										{stepName(c.step)} · {modelName(c.provider, c.model)} ·{" "}
										{formatNumber(c.tokens_in + c.tokens_out)} tokens ·{" "}
										{outcomeText(c.outcome)}
									</div>
								))}
							</CardBody>
						</Card>
					) : null}
				</div>
			) : null}
		</>
	);
}

type Calls = {
	calls: {
		id: number;
		at: string;
		step: string;
		provider: string | null;
		model: string | null;
		prompt_version: string | null;
		tokens_in: number;
		tokens_out: number;
		cost_usd: string;
		ms: number;
		attempts: number;
		outcome: string;
		error: string | null;
	}[];
	totals: {
		calls: number;
		tokens_in: number;
		tokens_out: number;
		cost_usd: string;
	};
};

export function ModelCallsPage() {
	const [trouble, setTrouble] = useState(false);
	const { data, isLoading, isError } = useQuery({
		queryKey: ["model-calls"],
		queryFn: () => api<Calls>("/api/admin/model-calls"),
	});
	const calls = data?.calls ?? [];
	const failed = calls.filter((c) => c.outcome !== "ok").length;
	const retried = calls.filter((c) => c.attempts > 1).length;
	const slowest = calls.reduce((m, c) => Math.max(m, c.ms), 0);
	const costed = data ? Number(data.totals.cost_usd) > 0 : false;
	const shown = trouble
		? calls.filter((c) => c.outcome !== "ok" || c.attempts > 1)
		: calls;
	return (
		<>
			<PageTitle sub="Each time the system asked an AI model for help, for example to write a sourcing note or read a quotation: whether it worked and how long it took.">
				Model calls
			</PageTitle>
			{data && calls.length > 0 ? (
				<>
					<p className="mb-3 text-sm" role="status">
						{failed === 0
							? "Every recent call succeeded."
							: `${failed} of the ${calls.length} recent ${calls.length === 1 ? "call" : "calls"} did not succeed.`}
						{retried > 0 ? ` ${retried} needed more than one try.` : ""}
					</p>
					<div className="mb-4 grid gap-3 sm:grid-cols-3">
						<Card>
							<CardBody>
								<div className="text-2xl font-semibold">{failed}</div>
								<div className="text-sm text-muted-foreground">
									failed or refused
								</div>
							</CardBody>
						</Card>
						<Card>
							<CardBody>
								<div className="text-2xl font-semibold">
									{formatNumber(slowest)} ms
								</div>
								<div className="text-sm text-muted-foreground">
									slowest call
								</div>
							</CardBody>
						</Card>
						<Card>
							<CardBody>
								<div className="text-2xl font-semibold">
									{formatNumber(data.totals.calls)}
								</div>
								<div className="text-sm text-muted-foreground">
									calls in all
									{costed
										? `, $ ${Number(data.totals.cost_usd).toFixed(4)}`
										: ""}
								</div>
							</CardBody>
						</Card>
					</div>
					{costed ? null : (
						<p className="mb-3 text-xs text-muted-foreground">
							No cost is recorded for these calls (the models in use are free).
						</p>
					)}
					<label className="mb-3 flex items-center gap-2 text-sm">
						<input
							type="checkbox"
							className="size-4 accent-primary"
							checked={trouble}
							onChange={(e) => setTrouble(e.target.checked)}
						/>
						Show only calls that failed or needed a retry
					</label>
				</>
			) : null}
			<Card>
				{shown.length > 0 ? (
					<Table stack>
						<thead>
							<tr>
								<Th>When</Th>
								<Th>Step</Th>
								<Th>Model</Th>
								<Th className="text-right">Tokens in/out</Th>
								{costed ? <Th className="text-right">Cost $</Th> : null}
								<Th className="text-right">Time</Th>
								<Th>Outcome</Th>
							</tr>
						</thead>
						<tbody>
							{shown.map((c) => (
								<tr key={c.id}>
									<Td label="When" className="whitespace-nowrap">
										{formatDateTime(c.at)}
									</Td>
									<Td label="Step">{stepName(c.step)}</Td>
									<Td label="Model">{modelName(c.provider, c.model)}</Td>
									<Td
										label="Tokens in/out"
										className="text-right whitespace-nowrap"
									>
										{formatNumber(c.tokens_in)}/{formatNumber(c.tokens_out)}
									</Td>
									{costed ? (
										<Td label="Cost $" className="text-right">
											{Number(c.cost_usd).toFixed(4)}
										</Td>
									) : null}
									<Td label="Time" className="text-right whitespace-nowrap">
										{formatNumber(c.ms)} ms
									</Td>
									<Td label="Outcome">
										<Badge tone={c.outcome === "ok" ? "success" : "danger"}>
											{outcomeText(c.outcome)}
										</Badge>
										{c.attempts > 1 ? (
											<div className="text-xs text-muted-foreground">
												{c.attempts} tries
											</div>
										) : null}
										{c.error ? (
											<div className="text-xs text-danger-text">{c.error}</div>
										) : null}
									</Td>
								</tr>
							))}
						</tbody>
					</Table>
				) : null}
				<ListStatus loading={isLoading} failed={isError} />
				{data && calls.length === 0 ? (
					<Empty>
						No model calls yet. A call is listed here each time the Autopilot or
						an assistant asks a model for help, with how it ended.
					</Empty>
				) : null}
				{data && calls.length > 0 && shown.length === 0 ? (
					<Empty>No call failed or needed a retry.</Empty>
				) : null}
			</Card>
		</>
	);
}
