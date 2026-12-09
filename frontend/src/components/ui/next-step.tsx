import { Link, type LinkComponentProps } from "@tanstack/react-router";
import type { ButtonHTMLAttributes } from "react";
import { cn } from "../../lib/utils";
import { Td, Th } from "./table";

// One same-size soft green button per row (the main app's "Next step": ui/STANDARDS.md); the colours are `.btn-next`.
const look =
	"btn-next inline-flex min-h-8 w-[6.5rem] max-w-full cursor-pointer items-center justify-center overflow-hidden rounded-md border px-2 text-[13px] font-medium whitespace-nowrap text-ellipsis transition-colors disabled:pointer-events-none disabled:opacity-50";

/** The heading of the column that holds the row's one action. */
export function NextStepTh() {
	return <Th className="text-right">Next step</Th>;
}

/** The cell of that column: the action sits at the right edge. */
export function NextStepTd({ children }: { children?: React.ReactNode }) {
	return (
		<Td label="Next step" className="text-right">
			{children}
		</Td>
	);
}

export function NextStep({
	className,
	type = "button",
	...props
}: ButtonHTMLAttributes<HTMLButtonElement>) {
	return <button type={type} className={cn(look, className)} {...props} />;
}

/** The same button, when the action opens a page. */
export function NextStepLink({ className, ...props }: LinkComponentProps<"a">) {
	return <Link className={cn(look, className)} {...props} />;
}
