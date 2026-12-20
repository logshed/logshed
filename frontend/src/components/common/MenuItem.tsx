import React from 'react';

export interface MenuItemProps extends React.ComponentPropsWithRef<'button'> {
  tone?: 'default' | 'danger';
  align?: 'center' | 'start';
  icon?: React.ReactNode;
}

/**
 * A single action row inside a dropdown or overflow menu (`role="menuitem"`).
 * `className` is for layout only.
 */
export const MenuItem: React.FC<MenuItemProps> = ({
  tone = 'default',
  align = 'center',
  icon,
  type = 'button',
  className,
  children,
  ...rest
}) => {
  const hoverTone = tone === 'danger' ? 'enabled:hover:text-danger-400' : 'enabled:hover:text-fg-max';
  const alignClass = align === 'start' ? 'items-start' : 'items-center';
  const look = `w-full flex ${alignClass} gap-2 px-3 py-2 text-left text-fg-soft enabled:hover:bg-raised ${hoverTone} enabled:cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed focus-visible:outline-hidden focus-visible:bg-raised`;
  return (
    <button
      type={type}
      role="menuitem"
      className={className ? `${look} ${className}` : look}
      {...rest}
    >
      {icon}
      {children}
    </button>
  );
};
