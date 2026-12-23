// Use an empty browser profile. Never export cookies or print a session response.
const { randomBytes } = require("node:crypto");
const { createRequire } = require("node:module");
const { resolve } = require("node:path");

function target(origin, team) {
    const url = new URL(origin);
    const label = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
    if (
        url.protocol !== "https:" ||
        origin !== url.origin ||
        url.port ||
        !url.hostname.includes(".") ||
        !url.hostname.split(".").every((part) => label.test(part)) ||
        /^[0-9.]+$/.test(url.hostname) ||
        !team ||
        !label.test(team)
    ) {
        throw Error("Invalid Studio origin or Access team");
    }
    const probe = randomBytes(16).toString("hex");
    const path = "/v1/session?probe=" + probe;
    return {
        url: origin + path,
        probe,
        path,
        login: "https://" + team + ".cloudflareaccess.com/cdn-cgi/access/login/" + url.hostname,
    };
}

async function anonymous(check, request = fetch) {
    for (const accept of ["text/html", "application/json"]) {
        const response = await request(check.url, {
            headers: { accept, "cache-control": "no-store" },
            redirect: "manual",
            signal: AbortSignal.timeout(10000),
        });
        await response.body?.cancel();
        if (accept === "application/json" && [401, 403].includes(response.status)) continue;
        const location = response.headers.get("location");
        if (response.status !== 302 || !location) throw Error("Expected company sign-in");
        const next = new URL(location);
        if (
            next.hash ||
            next.username ||
            next.password ||
            next.origin + next.pathname !== check.login ||
            next.searchParams.getAll("redirect_url").length !== 1 ||
            next.searchParams.get("redirect_url") !== check.path
        ) {
            throw Error("Unexpected sign-in target");
        }
    }
}

async function signedIn(request, check, release) {
    const response = await request.get(check.url, {
        headers: { accept: "application/json", "cache-control": "no-store" },
        maxRedirects: 0,
        timeout: 15000,
    });
    try {
        if (
            response.status() !== 200 ||
            response.url() !== check.url ||
            response.headers()["cache-control"] !== "no-store" ||
            !/^application\/json(?:;|$)/i.test(response.headers()["content-type"] || "")
        ) {
            throw Error("Unexpected sign-in response");
        }
        const result = await response.json();
        if (
            result.check !== "studio-company-sign-in/v1" ||
            result.probe !== check.probe ||
            result.release !== release ||
            Object.keys(result).length !== 3
        ) {
            throw Error("Wrong operator or release");
        }
    } finally {
        await response.dispose();
    }
}

async function run([origin, team, release, ...extra]) {
    console.log("Checking that anonymous browsers and API clients are denied.");
    if (extra.length || !/^[0-9a-f]{64}$/.test(release)) {
        throw Error("Expected origin, team and release fingerprint");
    }
    const login = target(origin, team);
    await anonymous(login);
    console.log("Anonymous access denied. Opening a temporary Chromium window.");
    const studio = createRequire(resolve(__dirname, "../../../packages/studio/package.json"));
    const browser = await studio("playwright").chromium.launch({ headless: false });
    try {
        const context = await browser.newContext({ acceptDownloads: false });
        const page = await context.newPage();
        console.log("Sign in to the isolated operator in the temporary browser window.");
        await page.goto(login.url, { waitUntil: "commit" });
        await page.waitForURL(login.url, { waitUntil: "domcontentloaded", timeout: 180000 });
        const check = target(origin, team);
        console.log("Checking workspace permissions and matching the reviewed image.");
        await signedIn(context.request, check, release);
        console.log("Checking the same URL again without sign-in.");
        // A cached authorized response must never work in a fresh anonymous client.
        await anonymous(check);
        console.log(JSON.stringify({ release, company_sign_in: true, anonymous_denied: true }));
    } finally {
        await browser.close();
    }
}

if (require.main === module) {
    run(process.argv.slice(2)).catch(() => {
        console.error("Studio check failed. Verify the Access route, operator and image fingerprint.");
        process.exitCode = 1;
    });
}

module.exports = { target, anonymous, signedIn };
