import fs from 'node:fs';
import path from 'node:path';
import { parseMonthFile } from './parse-md';
import type { Call } from './types';

export type VideoMetadata = Pick<Call, 'bv' | 'date' | 'videoTitle' | 'videoDuration'>;

export function loadVideoMetadata(dir: string): Map<string, VideoMetadata> {
  const videos = new Map<string, VideoMetadata>();
  const files = fs.readdirSync(dir).filter((file) => /^\d{4}-\d{2}\.md$/.test(file)).sort();
  for (const file of files) {
    for (const video of parseMonthFile(path.join(dir, file))) {
      videos.set(video.bv, {
        bv: video.bv,
        date: video.date,
        videoTitle: video.title,
        videoDuration: video.duration,
      });
    }
  }
  return videos;
}

export function attachVideoMetadata(calls: Call[], videos: Map<string, VideoMetadata>): Call[] {
  return calls.map((call) => {
    const video = videos.get(call.bv);
    return {
      ...call,
      videoTitle: call.videoTitle || video?.videoTitle,
      videoDuration: call.videoDuration || video?.videoDuration,
    };
  });
}
