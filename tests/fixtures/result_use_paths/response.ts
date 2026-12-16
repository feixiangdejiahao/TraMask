import {
  HttpApi,
  HttpApiBuilder,
  HttpApiEndpoint,
  HttpApiGroup,
  HttpServer
} from "@effect/platform"
import { Context, Effect, Layer, Schema, Stream } from "effect"

class EventA extends Schema.TaggedClass<EventA>()("EventA", { value: Schema.String }) {}
const Event = Schema.Union(EventA)

class Repo extends Context.Tag("Repo")<Repo, { readonly get: () => Effect.Effect<string> }>() {
  static Live = Layer.succeed(this, { get: () => Effect.succeed("from-repo") })
}

class SSEApi extends HttpApiGroup.make("sse")
  .add(
    HttpApiEndpoint.sse("stream", "/stream")
      .addSuccess(Event)
  ) {}

class Api extends HttpApi.make("api").add(SSEApi) {}

const SSEApiLive = HttpApiBuilder.group(Api, "sse", (handlers) =>
  handlers.handle("stream", () =>
    Effect.gen(function*() {
      const repo = yield* Repo
      const value = yield* repo.get()
      return Stream.make(new EventA({ value }))
    }))
).pipe(Layer.provide(Repo.Live))

const { handler, dispose } = HttpApiBuilder.toWebHandler(
  Layer.mergeAll(
    HttpApiBuilder.api(Api),
    SSEApiLive,
    HttpServer.layerContext
  )
)

const response = await handler(new Request("http://localhost/stream"))
console.log("status", response.status)
console.log("body:", JSON.stringify(await response.text()))
await dispose()
