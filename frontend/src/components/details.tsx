import { Fragment } from "react";
import { label, valueText } from "../lib/words";

/** Details as a list of "Label: value" lines; nested values are indented. */
export function Details({ data }: { data: unknown }) {
	if (data === null || typeof data !== "object" || Array.isArray(data))
		return <p className="text-sm">{valueText(data)}</p>;
	const entries = Object.entries(data as Record<string, unknown>);
	if (entries.length === 0)
		return <p className="text-sm text-muted-foreground">Nothing recorded.</p>;
	return (
		<dl className="grid grid-cols-[minmax(6rem,12rem)_1fr] gap-x-4 gap-y-1 text-sm">
			{entries.map(([k, v]) => (
				<Fragment key={k}>
					<dt className="text-muted-foreground">{label(k)}</dt>
					<dd>
						{v !== null && typeof v === "object" && !Array.isArray(v) ? (
							<Details data={v} />
						) : (
							valueText(v)
						)}
					</dd>
				</Fragment>
			))}
		</dl>
	);
}
