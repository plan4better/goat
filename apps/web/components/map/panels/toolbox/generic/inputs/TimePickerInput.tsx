/**
 * Time Picker Input Component
 *
 * Renders a time picker for integer fields (seconds from midnight).
 */
import { Stack } from "@mui/material";

import TimePicker from "@p4b/ui/components/TimePicker";

import { useDayjsLocale } from "@/i18n/utils";

import type { ProcessedInput } from "@/types/map/ogc-processes";

import FormLabelHelper from "@/components/common/FormLabelHelper";
import { SELECTOR_HEIGHT } from "@/components/map/panels/common/Selector";
import { useFieldLabelColor } from "@/components/common/useFieldLabelColor";

interface TimePickerInputProps {
  input: ProcessedInput;
  value: number | undefined;
  onChange: (value: number) => void;
  disabled?: boolean;
}

export default function TimePickerInput({ input, value, onChange, disabled }: TimePickerInputProps) {
  const labelColor = useFieldLabelColor(disabled);
  const locale = useDayjsLocale();
  return (
    <Stack>
      <FormLabelHelper
        label={input.title}
        tooltip={input.description}
        color={labelColor}
        required={input.required}
      />
      <TimePicker
        locale={locale}
        time={value ?? (input.defaultValue as number) ?? 0}
        onChange={onChange}
        disabled={disabled}
        height={SELECTOR_HEIGHT}
      />
    </Stack>
  );
}
