/** The panels say what a row says, and say plainly what a row cannot. */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AdapterShape } from "../panels/AdapterShape";
import { FitFacts } from "../panels/FitFacts";
import { KeyValues } from "../panels/KeyValues";
import { ModelCard } from "../panels/ModelCard";
import { OutcomePill, StoppedByPill } from "../panels/OutcomePill";
import { SettingsDiff } from "../panels/SettingsDiff";
import { TableNotes } from "../panels/States";
import { fit } from "./fixtures";

describe("an adapter's panels", () => {
  it("shows the fit: what ended it, how far it got, its loss and its memory against the card", () => {
    render(<FitFacts fit={fit()} />);
    expect(screen.getByText("Time cap")).toBeInTheDocument();
    expect(screen.getByText("400 of 1,000 planned (40%)")).toBeInTheDocument();
    expect(screen.getByText("1.900 → 0.620 (lowest 0.600)")).toBeInTheDocument();
    expect(screen.getByText("18.00 GB · 74.5% of the l4 card")).toBeInTheDocument();
    // 40 % of 25,000 records of 100 tokens in 1,800 s.
    expect(screen.getByText("556 tokens/s")).toBeInTheDocument();
  });

  it("says why a fit failed, and when part of a row could not be read", () => {
    render(
      <FitFacts
        fit={fit({ fit_status: "failed", fit_reason: "CUDA out of memory", telemetry_error: "weights:OSError" })}
      />,
    );
    expect(screen.getByText("CUDA out of memory")).toBeInTheDocument();
    expect(screen.getByText("weights:OSError")).toBeInTheDocument();
  });

  it("shows the adapter's shape from its own files", () => {
    render(<AdapterShape fit={fit()} />);
    expect(screen.getByText("rslora")).toBeInTheDocument();
    expect(screen.getByText("r = 32 · α = 32")).toBeInTheDocument();
    expect(screen.getByText("q_proj")).toBeInTheDocument();
    expect(screen.getByText("18.87 M (18,874,368)")).toBeInTheDocument();
    expect(screen.getByText("0.61%")).toBeInTheDocument();
    expect(screen.getByText("b5-orders-aaaaaaaa")).toBeInTheDocument();
  });

  it("shows the base model from the registry, with the fit's own parameter count and the card's link", () => {
    render(<ModelCard fit={fit()} />);
    expect(screen.getByText("3.08 B (3,075,098,624, counted by the fit)")).toBeInTheDocument();
    expect(screen.getByText("NeMo fine-tunes it")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /model card/ });
    expect(link).toHaveAttribute("href", expect.stringMatching(/^https:\/\/huggingface\.co\//));
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByText(/l4 · 22\.5 GiB/)).toBeInTheDocument();
  });

  it("estimates parameters for a fit that counted none, and says so for a model it does not know", () => {
    const { unmount } = render(<ModelCard fit={fit({ model_parameters: null })} />);
    expect(screen.getByText("≈ 3.08 B (from its weight files' size)")).toBeInTheDocument();
    unmount();
    render(<ModelCard fit={fit({ model_uri: "gs://b/models/mystery/9b/v1/", model_parameters: null })} />);
    expect(screen.getByText("Not in the compatibility registry")).toBeInTheDocument();
  });
});

describe("small pieces", () => {
  it("names an outcome and what ended a fit in words, never by colour alone", () => {
    render(
      <>
        <OutcomePill outcome="trained" />
        <OutcomePill outcome="reused" />
        <OutcomePill outcome="no_model" />
        <OutcomePill outcome="something_new" />
        <StoppedByPill stoppedBy="records" />
      </>,
    );
    for (const label of ["Trained", "Reused", "No model", "something_new", "Ran to its end"])
      expect(screen.getByText(label)).toBeInTheDocument();
  });

  it("lists whatever keys an engine's extras hold", () => {
    const { unmount } = render(
      <KeyValues
        title="Engine extras"
        values={{ top_p: 1, base_family: "smollm3", nested: { a: 1 } }}
        empty="nothing"
      />,
    );
    expect(screen.getByText("base_family")).toBeInTheDocument();
    expect(screen.getByText("smollm3")).toBeInTheDocument();
    expect(screen.getByText('{"a":1}')).toBeInTheDocument();
    unmount();
    render(<KeyValues title="Engine extras" values={{}} empty="The engine reported nothing more." />);
    expect(screen.getByText("The engine reported nothing more.")).toBeInTheDocument();
  });

  it("shows the settings that differ between the launches that trained two adapters", () => {
    const snapshot = (cap: number, rank: number) =>
      JSON.stringify({
        config_version: 1,
        values: {
          nemo: { fit_seconds_cap: cap, lora_rank: rank, fit_records: 25000 },
          io: { env: cap === 1800 ? "dev" : "prod" },
        },
        provenance: { "nemo.fit_seconds_cap": "file", "nemo.lora_rank": "file" },
      });
    render(<SettingsDiff labels={["orders · a", "orders · b"]} configs={[snapshot(1800, 32), snapshot(7200, 16)]} />);
    expect(screen.getByText("nemo.fit_seconds_cap")).toBeInTheDocument();
    expect(screen.getByText("nemo.lora_rank")).toBeInTheDocument();
    // The same in both, and a section a fit does not read: neither is a row.
    expect(screen.queryByText("nemo.fit_records")).not.toBeInTheDocument();
    expect(screen.queryByText("io.env")).not.toBeInTheDocument();
  });

  it("says when a launch left no snapshot, and when nothing differs", () => {
    const same = JSON.stringify({ config_version: 1, values: { nemo: { lora_rank: 32 } } });
    const { unmount } = render(<SettingsDiff labels={["a", "b"]} configs={[same, same]} />);
    expect(screen.getByText(/used the same nemo, serving, generation and sampling settings/)).toBeInTheDocument();
    unmount();
    render(<SettingsDiff labels={["a", "b"]} configs={[same, null]} />);
    expect(screen.getByText(/No config snapshot for b/)).toBeInTheDocument();
  });

  it("names a telemetry table the project does not have, and nothing else", () => {
    const { container, unmount } = render(<TableNotes warnings={["status: unknown value NEW"]} />);
    expect(container).toBeEmptyDOMElement();
    unmount();
    render(<TableNotes warnings={["table not found: p.q.serving_telemetry — create it with: bq mk …"]} />);
    expect(screen.getByText(/table not found: p\.q\.serving_telemetry/)).toBeInTheDocument();
  });
});
