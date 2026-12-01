import type { ReactElement, ReactNode } from 'react';

export type ReceiptSource = { id: string; start?: number };
export type RenderReceiptSources = (sources: readonly ReceiptSource[]) => ReactNode;

export default function CourseTrajectoryView(props: { events: readonly unknown[]; renderSources?: RenderReceiptSources }): ReactElement;
