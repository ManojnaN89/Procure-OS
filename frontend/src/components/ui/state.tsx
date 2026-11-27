import type { ReactNode } from "react";
import { Card, CardBody } from "./card";

/** What a section shows before its data is there: loading, or why it failed and what to do. */
export function LoadState({ failed, what }: { failed: boolean; what: string }) {
	return failed ? (
		<Card role="alert" className="border-danger">
			<CardBody className="text-sm text-danger-text">
				{what} could not load. Reload the page to try again; if it still fails,
				tell your administrator.
			</CardBody>
		</Card>
	) : (
		<Card aria-busy="true">
			<CardBody className="text-sm text-muted-foreground">
				Loading {what.toLowerCase()}…
			</CardBody>
		</Card>
	);
}

/** An empty list: what it means, and what to do next. */
export function Empty({ children }: { children: ReactNode }) {
	return <p className="px-5 py-4 text-sm text-muted-foreground">{children}</p>;
}

/** The line a list shows while it loads, or when it failed. */
export function ListStatus({
	loading,
	failed,
}: {
	loading: boolean;
	failed: boolean;
}) {
	if (failed)
		return (
			<p role="alert" className="px-5 py-4 text-sm text-danger-text">
				This list could not load. Reload the page to try again; if it still
				fails, tell your administrator.
			</p>
		);
	return loading ? (
		<p className="px-5 py-4 text-sm text-muted-foreground">Loading…</p>
	) : null;
}
