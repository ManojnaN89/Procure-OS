// Development and demo only (backend: platform/dev_switch.py; remove before release). The super admin's company and
// user switcher in the top bar, and the first "choose a company and a user" step after its sign-in. It shows only for a
// session the super admin opened (the token says so), so nobody else sees it or calls its API.

import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { api, claims, storeTokens } from "../lib/api";
import { select } from "../pages/setup-shared";
import { Button } from "./ui/button";

type Companies = {
	companies: { slug: string; name: string }[];
	current: { tenant: string; user_id: number } | null;
};
type Person = {
	user_id: number;
	name: string;
	role: string;
	title?: string;
	email: string;
};

async function switchTo(tenant: string, userId: string) {
	storeTokens(
		await api<{ access_token: string; refresh_token: string }>(
			"/api/dev/switch",
			{ method: "POST", json: { tenant, user_id: Number(userId) } },
		),
	);
	// a new person starts the app afresh, on their own home page
	window.location.assign("/admin/");
}

function useCompanies() {
	return useQuery({
		queryKey: ["dev", "companies"],
		queryFn: () => api<Companies>("/api/dev/companies"),
	});
}

function usePeople(tenant: string) {
	return useQuery({
		queryKey: ["dev", "users", tenant],
		queryFn: () =>
			api<Person[]>(`/api/dev/companies/${encodeURIComponent(tenant)}/users`),
		enabled: tenant !== "",
	});
}

function Lists({
	tenant,
	setTenant,
	user,
	setUser,
	className,
}: {
	tenant: string;
	setTenant: (v: string) => void;
	user: string;
	setUser: (v: string) => void;
	className: string;
}) {
	const companies = useCompanies();
	const people = usePeople(tenant);
	return (
		<>
			<select
				aria-label="Switch company"
				className={className}
				value={tenant}
				onChange={(e) => {
					setTenant(e.target.value);
					setUser("");
				}}
			>
				{tenant === "" ? <option value="">Choose a company</option> : null}
				{(companies.data?.companies ?? []).map((c) => (
					<option key={c.slug} value={c.slug}>
						{c.name}
					</option>
				))}
			</select>
			<select
				aria-label="Switch user"
				className={className}
				value={user}
				onChange={(e) => setUser(e.target.value)}
			>
				<option value="">Choose a user</option>
				{(people.data ?? []).map((p) => (
					<option key={p.user_id} value={String(p.user_id)}>
						{p.name} — {p.title ?? p.role}
					</option>
				))}
			</select>
		</>
	);
}

/** In the top bar, for a session the super admin switched into. Picking a user switches at once. */
export function DevSwitcher() {
	const c = claims();
	const [tenant, setTenant] = useState(c?.tenant ?? "");
	if (c?.via !== "superadmin") return null;
	return (
		<div className="hidden items-center gap-1.5 sm:flex">
			<Lists
				tenant={tenant}
				setTenant={setTenant}
				user={tenant === c.tenant ? c.sub : ""}
				setUser={(user) => {
					if (user) switchTo(tenant, user);
				}}
				className={`${select} w-auto max-w-48`}
			/>
		</div>
	);
}

/** After the super admin's first sign-in: choose a company and a user. */
export function DevChooser() {
	const [tenant, setTenant] = useState("");
	const [user, setUser] = useState("");
	const [error, setError] = useState("");

	async function submit(e: FormEvent) {
		e.preventDefault();
		try {
			await switchTo(tenant, user);
		} catch {
			setError("Could not switch to this user.");
		}
	}

	return (
		<form onSubmit={submit} className="space-y-3">
			<h1 className="mb-1 text-xl font-semibold">
				Choose a company and a user
			</h1>
			<p className="mb-5 text-sm text-muted-foreground">
				Development super admin: you work as the user you choose, with exactly
				their rights.
			</p>
			<div className="space-y-2">
				<Lists
					tenant={tenant}
					setTenant={setTenant}
					user={user}
					setUser={setUser}
					className={select}
				/>
			</div>
			{error ? (
				<p role="alert" className="text-sm text-danger">
					{error}
				</p>
			) : null}
			<Button type="submit" className="w-full" disabled={!user}>
				Open as this user
			</Button>
		</form>
	);
}
