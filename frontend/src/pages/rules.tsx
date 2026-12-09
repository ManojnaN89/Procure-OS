import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Badge } from "../components/ui/badge";
import { Card, CardBody, PageTitle } from "../components/ui/card";
import {
	NextStepLink,
	NextStepTd,
	NextStepTh,
} from "../components/ui/next-step";
import { ListStatus } from "../components/ui/state";
import { Table, Td, Th } from "../components/ui/table";
import { api } from "../lib/api";

type RuleRow = {
	key: string;
	published_version: number | null;
	draft_version: number | null;
};

export function RulesPage() {
	const { data, isLoading, isError } = useQuery({
		queryKey: ["rule", "list"],
		queryFn: () => api<RuleRow[]>("/api/admin/rules"),
	});
	return (
		<>
			<PageTitle sub="Decision tables you can edit in a table editor. Every change is a new version. Who approves what is set in Company setup.">
				Rules
			</PageTitle>
			<Card>
				<ListStatus loading={isLoading} failed={isError} />
				<Table>
					<thead>
						<tr>
							<Th>Table</Th>
							<Th>Live version</Th>
							<Th>Draft</Th>
							<NextStepTh />
						</tr>
					</thead>
					<tbody>
						{data?.map((r) => (
							<tr key={r.key}>
								<Td>{r.key}</Td>
								<Td>
									{r.published_version ? (
										<Badge tone="success">{`v${r.published_version}`}</Badge>
									) : (
										"none"
									)}
								</Td>
								<Td>
									{r.draft_version ? (
										<Badge tone="warning">{`v${r.draft_version}`}</Badge>
									) : (
										""
									)}
								</Td>
								<NextStepTd>
									<NextStepLink to="/rules/$key" params={{ key: r.key }}>
										Review
									</NextStepLink>
								</NextStepTd>
							</tr>
						))}
					</tbody>
				</Table>
				{data?.length === 0 ? (
					<CardBody className="text-sm text-muted-foreground">
						No decision tables yet. The approval chains, buying route and other
						versioned rules are set in{" "}
						<Link to="/setup" className="text-primary underline">
							Company setup
						</Link>
						; this page is for decision tables edited in a table editor.
					</CardBody>
				) : null}
			</Card>
		</>
	);
}
