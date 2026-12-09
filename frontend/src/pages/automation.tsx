import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { SwitchDialog } from "../components/kill-switch";
import { AutopilotStar } from "../components/ui/autopilot-star";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardBody, CardHeader, PageTitle } from "../components/ui/card";
import { Field, Input } from "../components/ui/input";
import { NextStep, NextStepTd, NextStepTh } from "../components/ui/next-step";
import { Table, Td, Th } from "../components/ui/table";
import { TabPanel, Tabs } from "../components/ui/tabs";
import { api } from "../lib/api";
import { can, useMe } from "../lib/me";
import { plainWords } from "../lib/words";
import { CapabilitiesCard } from "./automation-capabilities";
import { select } from "./setup-shared";

type Decision = {
	decision_type: string;
	label: string;
	help: string;
	locked: boolean;
	level: string;
	levels: string[];
	value_cap: string | null;
	min_confidence: string | null;
	max_wrong_rate: string | null;
	record: { automatic: number; wrong: number };
	note: string | null;
};
type Automation = {
	kill_switch: boolean;
	decisions: Decision[];
	last_kill_switch: { at: string; reason: string } | null;
};

// Short names in the list; what each level means is said once, under the table's title.
const LEVEL_LABEL: Record<string, string> = {
	off: "Off",
	propose: "Recommend",
	auto: "Act within limits",
};

export function AutomationPage() {
	const queryClient = useQueryClient();
	const me = useMe();
	const allowed = can(me.data, "admin.settings");
	const data = useQuery({
		queryKey: ["setup-automation"],
		queryFn: () => api<Automation>("/api/setup/automation"),
		enabled: allowed,
	});
	const [reason, setReason] = useState("");
	const [error, setError] = useState("");
	const [edits, setEdits] = useState<Record<string, Partial<Decision>>>({});
	// Two of the three jobs are tabs; the kill switch stays above them: an emergency stop is never hidden
	// behind a tab.
	const [tab, setTab] = useState("decisions");

	// The stop has its own dialog and never waits for a decision row that is saving.
	const [busy, setBusy] = useState(false);
	const [stopOpen, setStopOpen] = useState(false);
	const [saved, setSaved] = useState("");
	async function call(path: string, json: unknown) {
		if (!reason.trim()) {
			setError("Write the reason for the change first.");
			document.getElementById("change-reason")?.focus();
			return;
		}
		setBusy(true);
		try {
			const result = await api<{ status: string }>(path, {
				method: "PUT",
				json,
			});
			setError("");
			setSaved(
				result.status === "unchanged"
					? "No change was needed."
					: "Applied immediately and logged. The director is emailed.",
			);
			setEdits({});
			await queryClient.invalidateQueries({ queryKey: ["setup-automation"] });
			await queryClient.invalidateQueries({ queryKey: ["setup-history"] });
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	}
	const d = data.data;
	if (me.data && !allowed)
		return <PageTitle sub="This page is for the Admin.">Automation</PageTitle>;
	if (!d)
		return (
			<>
				<PageTitle sub="How much the platform may do without a person.">
					Automation
				</PageTitle>
				<CardBody className={data.isError ? "text-danger" : undefined}>
					{data.isError
						? "The automation controls could not load. Reload the page to try again."
						: "Loading."}
				</CardBody>
			</>
		);

	return (
		<>
			<PageTitle sub="How much the platform may do without a person. Payment runs, activating a supplier and releasing a payment block are always decided by a person.">
				Automation
			</PageTitle>
			<Card className={`mb-4 ${d.kill_switch ? "border-danger" : ""}`}>
				<CardBody className="flex flex-wrap items-center justify-between gap-3">
					<div>
						<strong>
							{d.kill_switch
								? "The emergency stop is ON: nothing runs automatically."
								: "The emergency stop is off."}
						</strong>
						<div className="text-sm text-muted-foreground">
							Stopping takes effect at once and stops every automatic action at
							its next decision. People can still do everything by hand.
							Starting automation again also takes effect immediately.
							{d.last_kill_switch
								? ` Last changed ${d.last_kill_switch.at.slice(0, 10)}: ${d.last_kill_switch.reason}`
								: ""}
						</div>
					</div>
					<Button
						variant={d.kill_switch ? "outline" : "danger"}
						onClick={() => setStopOpen(true)}
					>
						{d.kill_switch ? "Resume automation" : "Stop all automation"}
					</Button>
					{stopOpen ? (
						<SwitchDialog
							stopped={d.kill_switch}
							onClose={() => setStopOpen(false)}
						/>
					) : null}
				</CardBody>
			</Card>
			<Card className="mb-4">
				<CardBody>
					<Field label="Reason for the change you are about to make (needed for every change)">
						<Input
							id="change-reason"
							required
							value={reason}
							onChange={(e) => setReason(e.target.value)}
							placeholder="For example: no wrong awards for a month"
						/>
					</Field>
				</CardBody>
			</Card>
			{error ? (
				<p role="alert" className="mb-3 text-sm text-danger-text">
					{error}
				</p>
			) : null}
			{saved && !error ? (
				<p role="status" className="mb-3 text-sm text-success-text">
					{saved}
				</p>
			) : null}
			<Tabs
				id="automation"
				className="mb-4"
				label="Automation jobs"
				groups={[
					{
						tabs: [
							{ id: "decisions", label: "Decision levels" },
							{ id: "capabilities", label: "AI features" },
						],
					},
				]}
				active={tab}
				onChange={setTab}
			/>
			<TabPanel id="automation" tab={tab}>
				{tab === "decisions" ? (
					<Card>
						<CardHeader className="font-medium">
							What Autopilot may do
							<p className="mt-1 text-sm font-normal text-muted-foreground">
								Off: the platform does nothing. Recommend: it prepares the
								decision and a person approves each one. Act within limits: it
								decides by itself while the value, confidence and error limits
								hold. Confidence and error rate are fractions (0.9 is 90 out of
								100).
							</p>
						</CardHeader>
						<Table stack>
							<thead>
								<tr>
									<Th>Decision</Th>
									<Th>Level</Th>
									<Th>Value cap (₹)</Th>
									<Th>Confidence at least</Th>
									<Th>Wrong rate at most</Th>
									<Th>Last 30 days</Th>
									<NextStepTh />
								</tr>
							</thead>
							<tbody>
								{d.decisions.map((row) => {
									const edit = edits[row.decision_type] ?? {};
									const level = edit.level ?? row.level;
									const cap = edit.value_cap ?? row.value_cap ?? "";
									const conf = edit.min_confidence ?? row.min_confidence ?? "";
									const wrong = edit.max_wrong_rate ?? row.max_wrong_rate ?? "";
									const set = (patch: Partial<Decision>) =>
										setEdits({
											...edits,
											[row.decision_type]: { ...edit, ...patch },
										});
									return (
										<tr key={row.decision_type}>
											<Td>
												{row.label}
												<div className="text-xs text-muted-foreground">
													{plainWords(row.locked ? row.note : row.help)}
												</div>
											</Td>
											<Td label="Level" className="min-w-48">
												{row.locked ? (
													<Badge tone="info">person only</Badge>
												) : (
													<select
														className={select}
														aria-label={`${row.label}: level`}
														value={level}
														onChange={(e) => set({ level: e.target.value })}
													>
														{row.levels.map((l) => (
															<option key={l} value={l}>
																{LEVEL_LABEL[l] ?? l}
															</option>
														))}
													</select>
												)}
											</Td>
											{row.locked || row.decision_type === "po.send" ? (
												<Td
													colSpan={3}
													className="text-xs text-muted-foreground"
												>
													{plainWords(row.note)}
												</Td>
											) : (
												<>
													<Td label="Value cap (₹)">
														<Input
															inputMode="decimal"
															className="w-28"
															aria-label={`${row.label}: value cap`}
															value={cap}
															placeholder="no cap"
															onChange={(e) =>
																set({ value_cap: e.target.value })
															}
														/>
													</Td>
													<Td label="Confidence at least">
														<Input
															inputMode="decimal"
															className="w-28"
															aria-label={`${row.label}: confidence at least`}
															value={conf}
															onChange={(e) =>
																set({ min_confidence: e.target.value })
															}
														/>
													</Td>
													<Td label="Wrong rate at most">
														<Input
															inputMode="decimal"
															className="w-28"
															aria-label={`${row.label}: wrong rate at most`}
															value={wrong}
															onChange={(e) =>
																set({ max_wrong_rate: e.target.value })
															}
														/>
													</Td>
												</>
											)}
											<Td label="Last 30 days" className="whitespace-nowrap">
												<AutopilotStar />
												{row.record.automatic} automatic
												{row.record.wrong ? (
													<span className="text-danger">
														, {row.record.wrong} wrong
													</span>
												) : null}
											</Td>
											<NextStepTd>
												{row.locked ? null : (
													<NextStep
														disabled={busy || !edits[row.decision_type]}
														onClick={() =>
															call(
																`/api/setup/automation/${row.decision_type}`,
																{
																	level,
																	value_cap: cap === "" ? null : cap,
																	min_confidence: conf === "" ? "0.9" : conf,
																	max_wrong_rate: wrong === "" ? "0.02" : wrong,
																	reason: reason.trim(),
																},
															)
														}
													>
														Save
													</NextStep>
												)}
											</NextStepTd>
										</tr>
									);
								})}
							</tbody>
						</Table>
					</Card>
				) : (
					<CapabilitiesCard reason={reason} />
				)}
			</TabPanel>
		</>
	);
}
