import {
	type HTMLAttributes,
	type TdHTMLAttributes,
	type ThHTMLAttributes,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import { formatInr } from "../../lib/format";
import { cn } from "../../lib/utils";

/**
 * The wrapper scrolls sideways inside the card, so a wide table never makes the whole page scroll on a phone; on a
 * phone a fade on the right edge shows that there is more. With `stack`, a phone shows each row as a card of
 * "label: value" lines instead (the cells carry their `label`).
 */
export function Table({
	className,
	stack = false,
	...props
}: HTMLAttributes<HTMLTableElement> & { stack?: boolean }) {
	const area = useRef<HTMLDivElement>(null);
	const [atEnd, setAtEnd] = useState(false);
	const check = useCallback(() => {
		const el = area.current;
		if (el) setAtEnd(el.scrollLeft + el.clientWidth >= el.scrollWidth - 2);
	}, []);
	useEffect(() => {
		check();
		window.addEventListener("resize", check);
		return () => window.removeEventListener("resize", check);
	}, [check]);
	return (
		<div className={cn("scroll-cue", atEnd && "at-end")}>
			<section
				ref={area}
				className="scroll-area"
				onScroll={check}
				// a scrolling region has to be reachable by keyboard
				// biome-ignore lint/a11y/noNoninteractiveTabindex: lets the keyboard scroll a wide table
				tabIndex={0}
				aria-label="Table, scrolls sideways"
			>
				<table
					className={cn(
						"w-full border-collapse text-sm",
						stack && "stack",
						className,
					)}
					{...props}
				/>
			</section>
		</div>
	);
}

export function Th({
	className,
	scope = "col",
	...props
}: ThHTMLAttributes<HTMLTableCellElement>) {
	return (
		<th
			scope={scope}
			className={cn(
				"border-b border-border bg-surface-muted px-3 py-2.5 text-left text-xs font-semibold text-muted-foreground whitespace-nowrap",
				className,
			)}
			{...props}
		/>
	);
}

export function Td({
	className,
	label,
	...props
}: TdHTMLAttributes<HTMLTableCellElement> & { label?: string }) {
	return (
		<td
			data-label={label}
			className={cn("border-b border-border px-3 py-2.5 align-top", className)}
			{...props}
		/>
	);
}

/** The heading of a money column: right aligned like its figures. */
export function MoneyTh({
	className,
	...props
}: ThHTMLAttributes<HTMLTableCellElement>) {
	return <Th className={cn("text-right", className)} {...props} />;
}

/** A rupee amount in a table: full rupees with paise, Indian grouping, right aligned (₹1,23,456.00). */
export function MoneyTd({
	value,
	label,
	className,
	children,
	...props
}: Omit<TdHTMLAttributes<HTMLTableCellElement>, "children"> & {
	value?: string | number | null;
	label?: string;
	children?: React.ReactNode;
}) {
	return (
		<Td
			label={label}
			className={cn("text-right tabular-nums whitespace-nowrap", className)}
			{...props}
		>
			{value !== undefined ? formatInr(value) : null}
			{children}
		</Td>
	);
}
