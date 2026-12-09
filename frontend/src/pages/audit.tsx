import { useQuery } from "@tanstack/react-query";
import { type FormEvent, Fragment, useState } from "react";
import { Actor } from "../components/ui/autopilot-star";
import { Button } from "../components/ui/button";
import { Card, CardBody, PageTitle } from "../components/ui/card";
import { Field, Input } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { ListStatus } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";
import { formatDateTime } from "../lib/format";

type AuditRow = {
	id: number;
	at: string;
	actor_type: string;
	actor_id: string;
	action: string;
	entity: string;
	entity_id: string;
	before: unknown;
	after: unknown;
	reason: string | null;
	rule_version: string | null;
	model: string | null;
	prompt_version: string | null;
};

const EMPTY = { entity: "", entity_id: "", action: "", actor_id: "" };

export function AuditPage() {
	const [form, setForm] = useState(EMPTY);
	const [filters, setFilters] = useState(EMPTY);
	const [open, setOpen] = useState<number | null>(null);
	const [system, setSystem] = useState(false);
	const query = new URLSearchParams(
		Object.entries(filters).filter(([, v]) => v),
	).toString();
	const { data, isLoading, isError } = useQuery({
		queryKey: ["audit", query],
		queryFn: () => api<AuditRow[]>(`/api/admin/audit?${query}`),
	});

	const rows = (data ?? []).filter((r) => system || r.actor_type !== "system");

	function submit(e: FormEvent) {
		e.preventDefault();
		setFilters(form);
	}

	return (
		<>
			<PageTitle sub="Every change, who made it, and why. The log cannot be edited.">
				Audit log
			</PageTitle>
			<Card className="mb-4">
				<CardBody>
					<form
						onSubmit={submit}
						className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5"
					>
						<Field label="Entity">
							<Input
								value={form.entity}
								onChange={(e) => setForm({ ...form, entity: e.target.value })}
								placeholder="user, proposal, rule_table"
							/>
						</Field>
						<Field label="Entity id">
							<Input
								value={form.entity_id}
								onChange={(e) =>
									setForm({ ...form, entity_id: e.target.value })
								}
							/>
						</Field>
						<Field label="Action">
							<Input
								value={form.action}
								onChange={(e) => setForm({ ...form, action: e.target.value })}
								placeholder="rule.publish"
							/>
						</Field>
						<Field label="Actor id">
							<Input
								value={form.actor_id}
								onChange={(e) => setForm({ ...form, actor_id: e.target.value })}
							/>
						</Field>
						<div className="flex items-end gap-2">
							<Button type="submit">Search</Button>
							<Button
								variant="outline"
								onClick={() => {
									setForm(EMPTY);
									setFilters(EMPTY);
								}}
							>
								Clear
							</Button>
						</div>
					</form>
				</CardBody>
			</Card>
			<label className="mb-2 flex items-center gap-2 text-sm">
				<input
					type="checkbox"
					checked={system}
					onChange={(e) => setSystem(e.target.checked)}
				/>
				Show Autopilot events (sent emails, recorded events, switches)
			</label>
			<Card>
				<ListStatus loading={isLoading} failed={isError} />
				<Table stack>
					<thead>
						<tr>
							<Th>When</Th>
							<Th>Who</Th>
							<Th>Action</Th>
							<Th>On</Th>
							<Th>Why</Th>
							<NextStepTh />
						</tr>
					</thead>
					<tbody>
						{rows.map((r) => (
							<Fragment key={r.id}>
								<tr>
									<Td label="When" className="whitespace-nowrap">
										{formatDateTime(r.at)}
									</Td>
									<Td label="Who" className="whitespace-nowrap">
										<Actor
											by={
												r.actor_type === "system"
													? "system"
													: r.actor_type === "service" ||
															r.actor_type === "agent"
														? `${r.actor_type}:${r.actor_id}`
														: `${r.actor_type} ${r.actor_id}`
											}
										/>
									</Td>
									<Td label="Action">{r.action}</Td>
									<Td label="On" className="max-w-[16rem] break-all">
										{r.entity} {r.entity_id}
									</Td>
									<Td label="Why" className="max-w-[20rem]">
										{r.reason}
									</Td>
									<NextStepTd>
										<NextStep
											aria-expanded={open === r.id}
											onClick={() => setOpen(open === r.id ? null : r.id)}
										>
											{open === r.id ? "Hide" : "View"}
										</NextStep>
									</NextStepTd>
								</tr>
								{open === r.id ? (
									<tr>
										<Td colSpan={6} className="stack-wide">
											<pre className="max-w-full overflow-x-auto rounded-md bg-muted p-2 text-xs">
												{JSON.stringify(
													{
														before: r.before,
														after: r.after,
														rule_version: r.rule_version,
														model: r.model,
														prompt_version: r.prompt_version,
													},
													null,
													2,
												)}
											</pre>
										</Td>
									</tr>
								) : null}
							</Fragment>
						))}
					</tbody>
				</Table>
				{data && rows.length === 0 ? (
					<CardBody className="text-sm text-muted-foreground">
						{data.length === 0
							? "No matching entries."
							: "Only Autopilot events match. Tick “Show Autopilot events” to see them."}
					</CardBody>
				) : null}
			</Card>
		</>
	);
}
