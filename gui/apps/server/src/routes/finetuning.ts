/**
 * FINE-TUNING (ADR 0056): what a job of an engine that fine-tunes recorded in `adapter_fits` and
 * `serving_telemetry`, beside `validation_runs`.
 *
 *   GET /api/fine-tuning/engines         the engines that have fitted an adapter
 *   GET /api/fine-tuning/fits            `adapter_fits` rows, newest first, without their curves
 *   GET /api/fine-tuning/adapters?keys=  each adapter in full: lineage, curve, what it served
 *   GET /api/fine-tuning/jobs/:id        one job: its fits, its serving rows added up, its runs
 *
 * Both tables are optional in a deployment. A project that has not created one answers as a
 * project whose table is empty, and the response says which table is missing (`x-contract-warnings`).
 */
import { adapterKeysQuerySchema, fitsQuerySchema } from "@synthetic-platform/contracts";
import type { FastifyPluginAsync } from "fastify";
import { z } from "zod";

import { newContext } from "../providers/types";
import { parse, stamp, type RouteOptions } from "./context";

const jobParams = z.object({ id: z.string().min(1).max(200) });

export const fineTuningRoutes: FastifyPluginAsync<RouteOptions> = (app, { provider }) => {
  app.get("/api/fine-tuning/engines", async (_request, reply) => {
    const ctx = newContext();
    const engines = await provider.fineTuningEngines(ctx);
    stamp(reply, provider, ctx);
    return { engines };
  });
  app.get("/api/fine-tuning/fits", async (request, reply) => {
    const q = parse(fitsQuerySchema, request.query);
    const ctx = newContext();
    const fits = await provider.adapterFits(q, ctx);
    stamp(reply, provider, ctx);
    return fits;
  });
  app.get("/api/fine-tuning/adapters", async (request, reply) => {
    const { keys } = parse(adapterKeysQuerySchema, request.query);
    const ctx = newContext();
    const adapters = await provider.adapters(keys, ctx);
    stamp(reply, provider, ctx);
    return adapters;
  });
  app.get("/api/fine-tuning/jobs/:id", async (request, reply) => {
    const { id } = parse(jobParams, request.params);
    const ctx = newContext();
    const job = await provider.fineTuningJob(id, ctx);
    stamp(reply, provider, ctx);
    if (!job)
      return reply
        .code(404)
        .send({ statusCode: 404, error: "Not Found", message: `no fine-tuning record of job "${id}"` });
    return job;
  });
  return Promise.resolve();
};
