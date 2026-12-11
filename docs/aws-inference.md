# Frontier models through Bedrock Converse

Studio's **Add endpoint** flow supports **Converse** under the advanced Bedrock
interface field. Choose **Reviewed region group** when a model requires a
geographic inference profile. Enter the underlying foundation model ID, the
matching profile ID and every approved processing region. The AWS connection
check returns a routing digest. Review that digest in a new saved configuration
before approving the endpoint on the host. A changed profile, model, account or
region set blocks dispatch before prompt transmission.

This connection supports non-streaming text and the same JSON-action workflow
benchmarks as other model connections. Studio disables streaming for it. Native
tool calls, global profiles and arbitrary application profiles are deliberately
unavailable in this version. It uses the host's IAM identity, checks the account
and destination before each request, and makes one signed request with no hidden
retry or provider fallback. Failed calls retain their budget hold. Provider usage
is normalized into Faraday's existing token estimates; unexpected cache-write
charges remain unpriced and require reconciliation.

The generated access plan separates profile invocation from destination model
permissions. Destination models require the exact `bedrock:InferenceProfileArn`,
so the proposal does not also grant direct model invocation. Review effective
permissions, organization policies and the bounded smoke-test result before use.
See AWS's [profile permission examples](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-prereq.html).

The [Converse API](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html)
accepts foundation models and inference profiles. A geographic profile can process
data in any of its listed regions; a private connection to the runtime does not
restrict execution to the originating region. See AWS's
[cross-region inference documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/cross-region-inference.html).
