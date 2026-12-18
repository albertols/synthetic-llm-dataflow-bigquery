/**
 * FINE-TUNING tab, end to end against the BFF in mock mode (desktop 1440 px and mobile 390 px):
 * the tab lands on the one engine's inventory, the filters and the view live in the URL, two
 * adapters picked in the list open the compare view, an adapter's page shows its curve as a chart
 * and as a table, a job's page shows what its server did (and says so when a job recorded
 * nothing), unknown ids read "not found", and axe finds no serious or critical WCAG 2.2 AA
 * violation on any of the views. No console errors anywhere.
 */
import { AxeBuilder } from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const ENGINE = "b5_nemo_safe_synthesizer";
const SLOW = { timeout: 60_000 };

interface Fit {
  run_id: string;
  created_at: string;
  job_id: string | null;
  launch_run_id: string | null;
  landing_table: string | null;
  outcome: string | null;
  adapter_key: string | null;
  stopped_by: string | null;
}

function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}

async function expectNoSeriousViolations(page: Page, label: string) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(300);
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  const serious = results.violations
    .filter((violation) => violation.impact === "serious" || violation.impact === "critical")
    .map((v) => `${label}: ${v.id} → ${v.nodes.map((node) => node.target.join(" ")).join(" | ")}`);
  expect(serious).toEqual([]);
}

async function routeStamp(page: Page): Promise<{ routeId: string | null; search: Record<string, unknown> }> {
  const main = page.locator("main#main");
  return {
    routeId: await main.getAttribute("data-route-id"),
    search: JSON.parse((await main.getAttribute("data-route-search")) ?? "{}") as Record<string, unknown>,
  };
}

async function fits(request: APIRequestContext): Promise<Fit[]> {
  const response = await request.get(`/api/fine-tuning/fits?engine=${ENGINE}&limit=5000`);
  expect(response.ok()).toBe(true);
  return (await response.json()) as Fit[];
}

const table = (fit: Fit) => (fit.landing_table ?? "").split(".").pop()!;

test("the tab lands on the engine's inventory; filters, view and picks live in the URL", async ({ page, request }) => {
  const errors = watchErrors(page);
  const rows = await fits(request);
  await page.goto("/fine-tuning");
  await expect(page).toHaveURL(new RegExp(`/fine-tuning/${ENGINE}$`), SLOW);
  await expect(page).toHaveTitle("Adapters · Synthetic Platform");
  await expect(page.getByRole("heading", { level: 1, name: ENGINE })).toBeVisible();
  await expect.poll(async () => (await routeStamp(page)).routeId, SLOW).toBe("/fine-tuning/$engine");

  const adapters = page.getByRole("region", { name: "Adapters" }).or(page.getByLabel("Adapters", { exact: true }));
  const keys = new Set(rows.filter((row) => row.adapter_key).map((row) => row.adapter_key));
  await expect(page.locator("tr[data-adapter]")).toHaveCount(keys.size, SLOW);
  await expect(adapters.first()).toBeVisible();
  await expect(page.getByText("Cut by the time cap")).toBeVisible();
  await expect(page.getByText("Steps done against steps planned")).toBeVisible();

  // A filter is a URL: only the adapters a job reused.
  await page.goto(`/fine-tuning/${ENGINE}?outcome=%5B%22reused%22%5D`);
  const reused = new Set(rows.filter((row) => row.outcome === "reused").map((row) => row.adapter_key));
  await expect(page.locator("tr[data-adapter]")).toHaveCount(reused.size, SLOW);
  await expect(page.getByRole("button", { name: "Clear 1 filter" })).toBeVisible();

  // The same rows as jobs.
  await page.goto(`/fine-tuning/${ENGINE}?view=jobs`);
  const jobs = new Set(rows.map((row) => row.job_id ?? row.launch_run_id ?? row.run_id));
  await expect(page.locator("tr[data-job]")).toHaveCount(jobs.size, SLOW);
  expect((await routeStamp(page)).search.view).toBe("jobs");

  // A malformed search falls back to the default view instead of an error page.
  await page.goto(`/fine-tuning/${ENGINE}?view=nonsense&pick=%22broken`);
  await expect(page.locator("tr[data-adapter]").first()).toBeVisible(SLOW);
  await expectNoSeriousViolations(page, "inventory");
  expect(errors).toEqual([]);
});

test("two adapters picked in the list open the compare view", async ({ page, request }) => {
  const errors = watchErrors(page);
  const rows = await fits(request);
  const users = [
    ...new Set(rows.filter((row) => table(row) === "users" && row.adapter_key).map((row) => row.adapter_key!)),
  ];
  expect(users.length).toBeGreaterThanOrEqual(2);
  await page.goto(`/fine-tuning/${ENGINE}?table=%5B%22demo-project.synthetic_data.users%22%5D`);
  await expect(page.locator("tr[data-adapter]")).toHaveCount(users.length, SLOW);
  for (const key of users.slice(0, 2)) await page.locator(`tr[data-adapter="${key}"] input[type="checkbox"]`).check();
  await page.getByRole("link", { name: "Compare 2" }).click();

  await expect(page).toHaveURL(new RegExp(`/fine-tuning/${ENGINE}/compare`), SLOW);
  await expect(page).toHaveTitle("Compare adapters · Synthetic Platform");
  await expect(page.getByRole("heading", { level: 1, name: "Compare 2 adapters" })).toBeVisible(SLOW);
  await expect(page.getByText("Loss curves")).toBeVisible();
  // The two launches differ in the cap and the rank: the diff names both keys.
  const diff = page.getByLabel("Settings that differ");
  await expect(diff.getByText("nemo.fit_seconds_cap")).toBeVisible();
  await expect(diff.getByText("nemo.lora_rank")).toBeVisible();
  await expect(page.getByLabel("Fits compared").getByText("Steps share")).toBeVisible();
  await expectNoSeriousViolations(page, "compare");

  // Fewer than two keys is a prompt to pick, not an error.
  await page.goto(`/fine-tuning/${ENGINE}/compare`);
  await expect(page.getByText("Pick at least two adapters")).toBeVisible(SLOW);
  expect(errors).toEqual([]);
});

test("an adapter's page reads its fit, its curve and its lineage", async ({ page, request }) => {
  const errors = watchErrors(page);
  const rows = await fits(request);
  // The adapter the cap cut in the first launch and the second launch reused.
  const cut = rows.find((row) => row.outcome === "trained" && row.stopped_by === "seconds" && table(row) === "users")!;
  expect(cut).toBeDefined();
  await page.goto(`/fine-tuning/${ENGINE}/adapters/${cut.adapter_key}`);
  await expect(page).toHaveTitle("Adapter · Synthetic Platform");
  await expect(page.getByRole("heading", { level: 1 })).toContainText("users", SLOW);
  await expect(page.getByText("The time cap ended this fit")).toBeVisible();

  const curve = page.locator('[data-slot="chart-frame"]', { hasText: "Loss curve" });
  await expect(curve).toBeVisible();
  // The table twin of the chart: one row a logged step.
  await curve.getByRole("button", { name: "View data" }).click();
  await expect(curve.getByRole("table")).toBeVisible();
  await expect(curve.getByRole("columnheader", { name: "Loss" })).toBeVisible();
  await curve.getByRole("button", { name: "View chart" }).click();

  // A pill reads "Trained (This job fitted the adapter.)": its label, then what it means.
  const lineage = page.getByRole("region", { name: "Lineage", exact: true });
  await expect(lineage.getByText(/^Trained/)).toBeVisible();
  await expect(lineage.getByText(/^Reused/).first()).toBeVisible();
  await expect(page.getByRole("link", { name: /model card/ })).toHaveAttribute("rel", "noopener noreferrer");
  await expect(page.getByText("Settings that shape a fit")).toBeVisible();
  await expectNoSeriousViolations(page, "adapter");

  // A link from the lineage opens the job that trained it.
  await lineage.getByRole("link").first().click();
  await expect(page).toHaveURL(/\/fine-tuning\/jobs\//, SLOW);
  await expect.poll(async () => (await routeStamp(page)).routeId, SLOW).toBe("/fine-tuning/jobs/$jobId");

  await page.goto(`/fine-tuning/${ENGINE}/adapters/ffffffffffffffff`);
  await expect(page.getByText("No adapter with this key")).toBeVisible(SLOW);
  expect(errors).toEqual([]);
});

test("a job's page shows what its server did, and says so when it recorded nothing", async ({ page, request }) => {
  const errors = watchErrors(page);
  const rows = await fits(request);
  const first = rows.reduce((oldest, row) => (row.created_at < oldest.created_at ? row : oldest));
  await page.goto(`/fine-tuning/jobs/${first.job_id}`);
  await expect(page).toHaveTitle("Fine-tuning job · Synthetic Platform");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible(SLOW);
  await expect(page.getByText("Phases")).toBeVisible();
  await expect(page.getByRole("region", { name: "Adapters of the job" }).getByText(/^Failed/)).toBeVisible();
  await expect(page.getByLabel("Serving by table")).toBeVisible();
  const quantiles = page.getByLabel("Latency quantiles");
  await expect(quantiles.getByText("Time to first token")).toBeVisible();
  await expect(quantiles.getByText("End to end")).toBeVisible();
  await expect(page.getByRole("region", { name: "Workers", exact: true })).toBeVisible();

  // Which histogram is drawn is in the URL.
  await page.getByRole("combobox", { name: "Latency to draw" }).click();
  await page.getByRole("option", { name: "Queue" }).click();
  await expect.poll(async () => (await routeStamp(page)).search.latency).toBe("queue");
  await expect(page.getByText("Queue: distribution")).toBeVisible();
  await expectNoSeriousViolations(page, "job");

  // The launch of a project that had no serving_telemetry table yet: fits, and a reason for the rest.
  const silent = rows.find((row) => row.created_at.startsWith("2026-12-16"))!;
  await page.goto(`/fine-tuning/jobs/${silent.job_id}`);
  await expect(page.getByText("This job recorded no serving telemetry")).toBeVisible(SLOW);
  await expect(page.getByLabel("Adapters of the job")).toBeVisible();
  await expectNoSeriousViolations(page, "job without serving rows");

  await page.goto("/fine-tuning/jobs/not-a-job");
  await expect(page.getByText("No fine-tuning record of this job")).toBeVisible(SLOW);
  expect(errors.filter((error) => !error.includes("404"))).toEqual([]);
});

test("screenshots of the FINE-TUNING tab (set GUI_SHOTS_DIR to capture)", async ({ page, request }, testInfo) => {
  const dir = process.env.GUI_SHOTS_DIR;
  test.skip(!dir, "GUI_SHOTS_DIR not set");
  test.setTimeout(120_000);
  const width = testInfo.project.name === "mobile" ? 390 : 1440;
  const rows = await fits(request);
  const cut = rows.find((row) => row.outcome === "trained" && row.stopped_by === "seconds" && table(row) === "users")!;
  const first = rows.reduce((oldest, row) => (row.created_at < oldest.created_at ? row : oldest));
  const settle = async () => {
    await page.waitForLoadState("networkidle");
    // Lazy chart chunks and their first paint.
    await page.waitForTimeout(2500);
  };
  await page.goto(`/fine-tuning/${ENGINE}`);
  await expect(page.locator("tr[data-adapter]").first()).toBeVisible(SLOW);
  await settle();
  await page.screenshot({ path: `${dir}/finetuning-adapters-${width}.png`, fullPage: true });
  await page.goto(`/fine-tuning/${ENGINE}/adapters/${cut.adapter_key}`);
  await expect(page.getByText("The time cap ended this fit")).toBeVisible(SLOW);
  await settle();
  await page.screenshot({ path: `${dir}/finetuning-adapter-${width}.png`, fullPage: true });
  await page.goto(`/fine-tuning/jobs/${first.job_id}`);
  await expect(page.getByLabel("Latency quantiles")).toBeVisible(SLOW);
  await settle();
  await page.screenshot({ path: `${dir}/finetuning-job-${width}.png`, fullPage: true });
});
