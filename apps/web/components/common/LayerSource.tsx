import { Link } from "@mui/material";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useConnection } from "@/lib/api/connections";
import {
  type LayerSource as FeedSource,
  type LayerOrigin,
  originConnection,
  sourceLabel,
} from "@/lib/utils/layerOrigin";

import AddLayerDialog from "@/components/addLayer/AddLayerDialog";

interface LayerSourceProps {
  /** Where the layer's data comes from: a layer's own origin, or what the content feed says of it. */
  origin: LayerOrigin | FeedSource;
}

/**
 * A layer's Source row value (the Metadata tab, the dataset detail, the content list's details): what the data is
 * ("Map service (WMS)") and, for a layer drawn from a saved connection, the connection's name. The name is a link that
 * opens the connection in the Connect data dialog, as the content list does, only for a viewer who may read the
 * connection: the feed names a connection only to them, and for a layer read the connection is asked for (a refused
 * or unanswered read, or a public map, leaves the name as text). A trashed connection is named without a link, as
 * there is nothing left to open.
 */
const LayerSource = ({ origin }: LayerSourceProps) => {
  const { t } = useTranslation("common");
  const [open, setOpen] = useState(false);
  const label = sourceLabel(origin, t);
  const connection = originConnection(origin);
  const unknown = !!connection && !connection.trashed && connection.readable === undefined;
  const { connection: read } = useConnection(unknown ? connection.id : undefined);
  if (!connection) return <>{label}</>;
  const linked = !connection.trashed && (connection.readable === true || read?.id === connection.id);
  return (
    <>
      {label}
      {" · "}
      {linked ? (
        <Link
          component="button"
          type="button"
          variant="body2"
          underline="hover"
          onClick={() => setOpen(true)}
          sx={{ verticalAlign: "baseline", textAlign: "left" }}>
          {connection.name}
        </Link>
      ) : (
        connection.name
      )}
      {open && (
        <AddLayerDialog
          source="connect"
          connectionId={connection.id}
          readOnly
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
};

export default LayerSource;
