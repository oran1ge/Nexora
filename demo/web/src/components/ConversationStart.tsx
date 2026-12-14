import { BrandMark } from "./ui";

export function ConversationStart({ title }: { title: string }) {
  return (
    <div className="chat-start">
      <BrandMark size={42} />
      <h1>{title}</h1>
    </div>
  );
}
