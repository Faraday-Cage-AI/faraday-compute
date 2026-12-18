export const loraFields = [
    { key: "max_steps", label: "Training steps", max: 10000 },
    { key: "batch_size", label: "Batch size", max: 32 },
    {
        key: "gradient_accumulation_steps",
        label: "Gradient accumulation",
        max: 128,
    },
    { key: "lora_rank", label: "LoRA rank", max: 128 },
] as const;

export type LoRASettings = Partial<
    Record<(typeof loraFields)[number]["key"], number>
>;

export function validateSettings(values: LoRASettings) {
    for (const { key, label, max } of loraFields) {
        const n = values[key];
        if (n !== undefined && (!Number.isSafeInteger(n) || n < 1 || n > max))
            return label + " must be a whole number from 1 to " + max + ".";
    }
    return "";
}

export function matchesSettings(edited: LoRASettings, recipe: LoRASettings) {
    return loraFields.every(
        ({ key }) => edited[key] === undefined || recipe[key] === edited[key],
    );
}
