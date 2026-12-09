import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader } from "../components/ui/card";
import { Field, Input } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { LoadState } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";

type Capability = {
	code: string;
	label: string;
	enabled: boolean;
	decisions: { decision_type: string; label: string; level: string }[];
	checks: Record<string, unknown> | null;
	changed_at: string | null;
	changed_by: string | null;
	open_work: Record<string, number>;
};
type Capabilities = { capabilities: Capability[]; kill_switch: boolean };
type Cost = {
	month: string;
	spent_usd: string;
	cap_usd: string | null;
	warn_pct: number;
	by_capability: { capability: string; calls: number; cost_usd: string }[];
	unpriced_models: string[];
};
type Checks = {
	permission_tests: string;
	eval: string;
	eval_threshold: string;
	eval_result: string;
	tracing: boolean;
	switch_off_tested: boolean;
};
const NO_CHECKS: Checks = {
	permission_tests: "",
	eval: "",
	eval_threshold: "",
	eval_result: "",
	tracing: false,
	switch_off_tested: false,
};

const CHECK_LABEL = {
	permission_tests: "Access checks that pass",
	eval: "Accuracy test that was run",
	eval_threshold: "Its pass mark",
	eval_result: "Its result",
};

/** The AI capabilities (D49): one switch each. Turning on takes effect after the D54 checks. Turning off is immediate
 * and hands the open work to people. Below it, this month's AI spend against its budget. */
export function CapabilitiesCard({ reason }: { reason: string }) {
	const queryClient = useQueryClient();
	const data = useQuery({
		queryKey: ["setup-capabilities"],
		queryFn: () => api<Capabilities>("/api/setup/capabilities"),
	});
	const cost = useQuery({
		queryKey: ["setup-ai-cost"],
		queryFn: () => api<Cost>("/api/setup/ai-cost"),
	});
	const [opening, setOpening] = useState<string | null>(null);
	const [checks, setChecks] = useState<Checks>(NO_CHECKS);
	const [message, setMessage] = useState("");
	const [busy, setBusy] = useState(false);

	async function put(code: string, json: unknown) {
		if (!reason.trim()) {
			setMessage("Write the reason for the change first.");
			return;
		}
		setBusy(true);
		try {
			const got = await api<{ handed_over?: Record<string, number> }>(
				`/api/setup/capabilities/${code}`,
				{ method: "PUT", json },
			);
			setMessage(
				got.handed_over
					? `Switched off. Handed to people: ${got.handed_over.tasks} tasks.`
					: "Switched on immediately and logged. The director is emailed.",
			);
			setOpening(null);
			setChecks(NO_CHECKS);
			await queryClient.invalidateQueries({ queryKey: ["setup-capabilities"] });
			await queryClient.invalidateQueries({ queryKey: ["setup-history"] });
		} catch (e) {
			setMessage((e as Error).message);
		} finally {
			setBusy(false);
		}
	}
	const d = data.data;
	if (!d) return <LoadState failed={data.isError} what="The AI features" />;
	const c = cost.data;
	return (
		<Card className="mb-4">
			<CardHeader className="font-medium">AI features</CardHeader>
			{message ? (
				<p role="status" className="px-4 pt-2 text-sm">
					{message}
				</p>
			) : null}
			<Table>
				<thead>
					<tr>
						<Th>AI feature</Th>
						<Th>State</Th>
						<Th>Decisions it owns</Th>
						<Th>Open work</Th>
						<NextStepTh />
					</tr>
				</thead>
				<tbody>
					{d.capabilities.map((cap) => (
						<tr key={cap.code}>
							<Td>
								{cap.label}
								<div className="text-xs text-muted-foreground">{cap.code}</div>
							</Td>
							<Td>
								<Badge tone={cap.enabled ? "success" : "info"}>
									{cap.enabled ? "on" : "off"}
								</Badge>
							</Td>
							<Td className="text-xs">
								{cap.decisions
									.map((x) => `${x.label}: ${x.level}`)
									.join(", ") || "-"}
							</Td>
							<Td className="text-xs">
								{Object.entries(cap.open_work)
									.filter(([, n]) => n)
									.map(([k, n]) => `${n} ${k}`)
									.join(", ") || "none"}
							</Td>
							<NextStepTd>
								{cap.enabled ? (
									<NextStep
										disabled={busy}
										onClick={() => {
											// switching off is at once and hands open work to people: say so first
											if (
												window.confirm(
													`Switch off ${cap.label} now? Its open work goes to people immediately.`,
												)
											)
												put(cap.code, { on: false, reason: reason.trim() });
										}}
									>
										Switch off now
									</NextStep>
								) : (
									<NextStep
										disabled={busy}
										onClick={() =>
											setOpening(opening === cap.code ? null : cap.code)
										}
									>
										Switch on
									</NextStep>
								)}
							</NextStepTd>
						</tr>
					))}
				</tbody>
			</Table>
			{opening ? (
				<CardBody className="space-y-2">
					<div className="text-sm">
						Before {opening} is switched on: name the access checks, the
						accuracy test with its pass mark and result, and confirm that runs
						are recorded and that switching it off was tried. The change applies
						immediately, is logged, and the director is emailed.
					</div>
					{(
						[
							"permission_tests",
							"eval",
							"eval_threshold",
							"eval_result",
						] as const
					).map((k) => (
						<Field key={k} label={CHECK_LABEL[k]}>
							<Input
								value={checks[k]}
								onChange={(e) => setChecks({ ...checks, [k]: e.target.value })}
							/>
						</Field>
					))}
					{(["tracing", "switch_off_tested"] as const).map((k) => (
						<label key={k} className="mr-4 text-sm">
							<input
								type="checkbox"
								checked={checks[k]}
								onChange={(e) =>
									setChecks({ ...checks, [k]: e.target.checked })
								}
							/>{" "}
							{k === "tracing"
								? "Runs and model calls are recorded"
								: "Switching it off was tried"}
						</label>
					))}
					<div>
						<Button
							disabled={busy}
							onClick={() =>
								put(opening, { on: true, reason: reason.trim(), checks })
							}
						>
							Switch on
						</Button>
					</div>
				</CardBody>
			) : null}
			{c ? (
				<CardBody className="text-sm">
					<strong>AI spend in {c.month}:</strong> ${c.spent_usd}
					{c.cap_usd
						? ` of a budget of $${c.cap_usd} (warning at ${c.warn_pct}%)`
						: " (no budget set)"}
					.{" "}
					{c.by_capability
						.map((r) => `${r.capability}: ${r.calls} calls, $${r.cost_usd}`)
						.join("; ")}
					{c.unpriced_models.length
						? ` Models with no known price: ${c.unpriced_models.join(", ")}.`
						: ""}
				</CardBody>
			) : null}
		</Card>
	);
}
