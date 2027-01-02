import { useEffect, useState } from 'react';
import { smallPhoto } from '../smallPhoto';

export function FaceImg({ url }: { url?: string | null }) {
  const [broken, setBroken] = useState(false);
  useEffect(() => setBroken(false), [url]);
  if (!url || broken) return null;
  return (
    <img
      src={smallPhoto(url)}
      alt=""
      referrerPolicy="no-referrer"
      onError={() => setBroken(true)}
      className="absolute inset-0 w-full h-full rounded-full object-cover"
    />
  );
}
