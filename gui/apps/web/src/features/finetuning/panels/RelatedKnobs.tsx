import { Link } from "@tanstack/react-router";
import { SlidersHorizontal } from "lucide-react";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

import type { RelatedKnob } from "../lib/knobs";

/** The settings behind a view, each a link to its knob on the CONFIG tab. */
export function RelatedKnobs({
  title,
  description,
  knobs,
}: {
  title: string;
  description: string;
  knobs: readonly RelatedKnob[];
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="grid gap-1.5 text-sm sm:grid-cols-2">
          {knobs.map((knob) => (
            <li key={knob.id} className="flex min-w-0 items-baseline gap-2">
              <SlidersHorizontal aria-hidden="true" className="size-3.5 shrink-0 translate-y-0.5 text-text-3" />
              <span className="min-w-0">
                <Link
                  to="/config"
                  search={{ section: "amp", knob: knob.id }}
                  className="font-mono text-xs text-link underline-offset-4 hover:underline"
                >
                  {knob.key}
                </Link>
                <span className="ml-2 text-xs text-text-3">{knob.note}</span>
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
