import React, { useState } from "react";
import { Compass, MapPin } from "lucide-react";
import { recordImageLoadStatus, resolveDestinationVisual } from "../../utils/destinationMedia";

interface DestinationVisualProps {
  destination: string;
  subtitle?: string;
  badgeText?: string;
  verifiedPhotoUrl?: string | null;
  height?: number;
  className?: string;
}

export const DestinationVisual: React.FC<DestinationVisualProps> = ({
  destination,
  subtitle,
  badgeText,
  verifiedPhotoUrl = null,
  height = 152,
  className = "",
}) => {
  const visual = resolveDestinationVisual(destination, verifiedPhotoUrl);
  const [imgFailed, setImgFailed] = useState(false);
  const showImage = Boolean(visual.imageUrl) && !imgFailed;

  return (
    <div
      className={`tm-dest-cover ${className}`.trim()}
      style={{
        height,
        background: visual.gradient,
      }}
    >
      {showImage ? (
        <img
          src={visual.imageUrl!}
          alt={visual.alt}
          className="tm-dest-cover__img"
          loading="lazy"
          decoding="async"
          onLoad={() => recordImageLoadStatus(visual.imageUrl!, true)}
          onError={() => {
            recordImageLoadStatus(visual.imageUrl!, false);
            setImgFailed(true);
          }}
        />
      ) : (
        <div className="tm-dest-cover__pattern" aria-hidden="true">
          <Compass size={44} opacity={0.22} color="#FFFFFF" />
        </div>
      )}
      <div className="tm-dest-cover__scrim" aria-hidden="true" />
      <div className="tm-dest-cover__overlay">
        <div className="tm-dest-cover__top">
          <span className="tm-dest-cover__pill">{badgeText ?? visual.themeLabel}</span>
        </div>
        <div className="tm-dest-cover__bottom">
          <div className="tm-dest-cover__title">
            <MapPin size={15} />
            <span>{destination}</span>
          </div>
          {subtitle && <div className="tm-dest-cover__sub">{subtitle}</div>}
        </div>
      </div>
    </div>
  );
};
