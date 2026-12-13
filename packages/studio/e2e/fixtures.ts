import AxeBuilder from "@axe-core/playwright";
import { expect, test as base } from "@playwright/test";

export { expect };

/**
 * Every Studio test fails on a Content Security Policy violation, an uncaught page error,
 * a request to another origin, or a serious or critical accessibility issue on its final page.
 */
export const test = base.extend<{ guard: void }>({
    guard: [
        async ({ page, baseURL }, use) => {
            const origin = new URL(baseURL ?? "").origin;
            const problems: string[] = [];
            await page.addInitScript(() => {
                document.addEventListener(
                    "securitypolicyviolation",
                    (event) => {
                        console.error(
                            `Content Security Policy violation: ${event.violatedDirective} ${event.blockedURI}`,
                        );
                    },
                );
            });
            page.on("console", (message) => {
                if (/Content Security Policy/i.test(message.text()))
                    problems.push(message.text());
            });
            page.on("pageerror", (error) =>
                problems.push(`Page error: ${error.message}`),
            );
            page.on("request", (request) => {
                const url = new URL(request.url());
                if (
                    !["data:", "blob:"].includes(url.protocol) &&
                    url.origin !== origin
                ) {
                    problems.push(
                        `Request to another origin: ${request.url()}`,
                    );
                }
            });

            await use();

            if (!page.isClosed() && page.url().startsWith(origin)) {
                // Dialogs and sheets fade in and out, and a half-faded element fails the
                // contrast check, so check the page once finite animations have ended.
                await page.evaluate(async () => {
                    await Promise.all(
                        document
                            .getAnimations()
                            .filter(
                                (animation) =>
                                    animation.effect?.getTiming().iterations !==
                                    Infinity,
                            )
                            .map((animation) =>
                                animation.finished.catch(() => undefined),
                            ),
                    );
                    await new Promise((resolve) =>
                        requestAnimationFrame(resolve),
                    );
                });
                const { violations } = await new AxeBuilder({ page }).analyze();
                for (const violation of violations) {
                    if (
                        violation.impact === "serious" ||
                        violation.impact === "critical"
                    ) {
                        const targets = violation.nodes
                            .slice(0, 5)
                            .map((node) => node.target.join(" "))
                            .join(", ");
                        problems.push(
                            `Accessibility: ${violation.id} (${violation.help}) at ${targets}`,
                        );
                    }
                }
            }
            expect(problems).toEqual([]);
        },
        { auto: true },
    ],
});
