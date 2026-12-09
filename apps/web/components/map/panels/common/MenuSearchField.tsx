import { ListSubheader } from "@mui/material";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import SearchField from "@/components/common/SearchField";

/** The search box at the top of a long menu: the compact `SearchField`. Keys other than Escape stay in the box,
 * so typing does not jump between menu items. Holds its own text unless the menu passes `value`. */
export default function MenuSearchField({
  value,
  onChange,
}: {
  value?: string;
  onChange: (text: string) => void;
}) {
  const { t } = useTranslation("common");
  const [own, setOwn] = useState("");
  return (
    <ListSubheader sx={{ display: "flex", px: 2, pt: 1, pb: 1 }}>
      <SearchField
        size="compact"
        fullWidth
        autoFocus
        value={value ?? own}
        onChange={(next) => {
          setOwn(next);
          onChange(next);
        }}
        placeholder={t("search_placeholder_short")}
        onKeyDown={(event) => {
          if (event.key !== "Escape") event.stopPropagation();
        }}
      />
    </ListSubheader>
  );
}
