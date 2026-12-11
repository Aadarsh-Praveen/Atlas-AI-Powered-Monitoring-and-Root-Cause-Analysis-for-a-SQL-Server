// app/investigate/page.jsx: "Investigate now": queue a manual incident for Atlas's next job run.

import InvestigateForm from "../../components/InvestigateForm";
import { requireUser } from "../../lib/session";
import { investigateNow } from "../actions";

export const metadata = { title: "Investigate now" };

export default async function InvestigatePage() {
  await requireUser();
  return (
    <>
      <h1>Investigate now</h1>
      <InvestigateForm action={investigateNow} />
    </>
  );
}
