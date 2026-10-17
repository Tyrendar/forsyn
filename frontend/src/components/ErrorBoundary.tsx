import { Component, type ReactNode } from "react";

/** Contains a rendering failure to one panel instead of blanking the whole app. */
export class ErrorBoundary extends Component<
  { label: string; children: ReactNode },
  { error: Error | null }
> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    if (this.state.error)
      return (
        <p role="alert" className="text-sm text-bad">
          {this.props.label} failed to render: {this.state.error.message}
        </p>
      );
    return this.props.children;
  }
}
