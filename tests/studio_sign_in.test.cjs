const assert = require("node:assert/strict");
const test = require("node:test");
const { anonymous, signedIn, target } = require("../deploy/aws/studio/sign_in.cjs");

const origin = "https://preview.example.com";
const check = target(origin, "company");
const release = "0".repeat(64);
const redirect = check.login + "?redirect_url=" + encodeURIComponent(check.path);
const proof = { check: "studio-company-sign-in/v1", probe: check.probe, release };

test("use fresh probes and only a bare HTTPS origin and team", () => {
    assert.notEqual(check.url, target(origin, "company").url);
    for (const value of [
        "http://preview.example.com",
        "https://someone@preview.example.com",
        "https://127.0.0.1",
        origin + "?secret",
        origin + "/path",
        origin + ":123",
    ]) {
        assert.throws(() => target(value, "company"));
    }
    assert.throws(() => target(origin, "other.example.com"));
});

function edge(location, browser = 302, api = 401) {
    return async (url, options) => {
        assert.equal(url, check.url);
        assert.equal(options.redirect, "manual");
        assert.deepEqual(Object.keys(options.headers).sort(), ["accept", "cache-control"]);
        return options.headers.accept === "text/html"
            ? new Response(null, { status: browser, headers: { location } })
            : new Response(null, { status: api });
    };
}

test("verify the exact Access challenge and denial of unsigned API calls", async () => {
    await anonymous(check, edge(redirect));
    for (const bad of [
        edge(redirect, 200),
        edge(redirect, 302, 200),
        edge(redirect, 302, 503),
        edge(redirect.replace("company.", "other.")),
        edge(redirect.replace("https://", "https://user@")),
        edge(redirect.replace("preview.", "wrong.")),
        edge(redirect + "&redirect_url=unexpected"),
        edge(redirect.replace(check.probe, "stale")),
    ]) {
        await assert.rejects(anonymous(check, bad));
    }
});

test("require current company proof with the reviewed build and no session fields", async () => {
    const headers = { "cache-control": "no-store", "content-type": "application/json" };
    let disposed = 0;
    const request = (changes = {}) => ({
        get: async (url, options) => {
            assert.equal(url, check.url);
            assert.equal(options.maxRedirects, 0);
            return {
                url: () => url,
                status: () => 200,
                headers: () => headers,
                json: async () => proof,
                dispose: async () => disposed++,
                ...changes,
            };
        },
    });
    await signedIn(request(), check, release);
    const failures = [
        { status: () => 302 },
        { status: () => 403 },
        { url: () => origin + "/other" },
        { headers: () => ({ ...headers, "cache-control": "public" }) },
        { headers: () => ({ ...headers, "content-type": "text/html" }) },
        { json: () => ({ role: "operator", method: "operator_token" }) },
        { json: () => ({ ...proof, email: "private@example.com" }) },
        { json: () => ({ ...proof, probe: "old" }) },
        { json: () => ({ ...proof, release: "1".repeat(64) }) },
    ];
    for (const failure of failures) {
        await assert.rejects(signedIn(request(failure), check, release));
    }
    assert.equal(disposed, failures.length + 1);
});
